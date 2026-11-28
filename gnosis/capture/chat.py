"""Capture chat: tell GnosisLync what you know in plain sentences; it turns them into inbox drafts and answers
questions from the approved knowledge.

Without an AI provider the chat is rule-based (same extractor as documents, plus "X means Y" style input and
knowledge search for questions). With Claude configured it is conversational and asks follow-up questions.
Either way, captured items are drafts: nothing is accepted until reviewers approve it.
"""

from __future__ import annotations

import re
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text

from gnosis.capture.drafts import DraftContent, NewDraft, create_drafts
from gnosis.context import RequestContext
from gnosis.ingestion.extract import Candidate, extract_candidates, guess_domains
from gnosis.ingestion.llm import Assistant, AssistantError, ChatTurn
from gnosis.knowledge.lifecycle import Basis
from gnosis.knowledge.registry import Scope

QUESTION = re.compile(
    r"^\s*(what|who|how|why|when|where|which|is|are|does|do|can|should|explain|tell me|define|search|find)\b"
    r"|\?\s*$",
    re.IGNORECASE,
)
STOP = frozenset(
    {
        *("what", "who", "how", "why", "when", "where", "which", "is", "are", "does", "do", "can"),
        *("should", "explain", "tell", "me", "define", "search", "find", "the", "a", "an", "of", "in"),
        *("on", "for", "to", "about", "it", "this", "that", "our", "we", "us", "you", "there"),
    }
)
HELP = (
    "Tell me knowledge in plain sentences and I will turn it into drafts for review. For example:\n"
    "• “Arrears means instalments past their due date and still unpaid.”\n"
    "• “Interest is calculated as principal * rate * days / 360.”\n"
    "• “Loans above 1,000,000 EUR must be approved by the credit committee.”\n"
    "• “Rule: if a repayment date is a holiday, it moves to the next working day.”\n"
    "Ask a question (“What is arrears?”) and I will search the approved knowledge. "
    "Everything I capture lands in your Inbox, where you can edit it and send it for review."
)


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: str = Field(max_length=20000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[ChatMessage] = Field(min_length=1, max_length=60)
    scope: Scope = "SITE"
    shared: bool = False
    environment_id: UUID | None = None
    product_id: UUID | None = None
    session_ref: str | None = Field(default=None, max_length=100)


def search_knowledge(conn: Connection, query: str, limit: int = 6) -> list[dict[str, Any]]:
    words = [w for w in re.findall(r"[\w.-]+", query.lower()) if w not in STOP and len(w) > 1]
    if not words:
        return []
    q = " ".join(words)
    rows = conn.execute(
        text(
            """SELECT e.entity_id, e.kind, e.scope, v.name, v.definition, v.status,
                      ts_rank(v.search_tsv, plainto_tsquery('simple', :q)) +
                      similarity(v.name, :q) AS score
               FROM knowledge_entity e
               JOIN entity_head h ON h.entity_id = e.entity_id
               JOIN entity_version v ON v.version_id = coalesce(h.verified_version, h.working_version)
               WHERE v.search_tsv @@ to_tsquery('simple', :tsq) OR v.name % :q
                  OR v.name ILIKE '%' || :q || '%'
               ORDER BY (h.verified_version IS NOT NULL) DESC, score DESC LIMIT :n"""
        ),
        {
            "q": q,
            "tsq": " | ".join(re.sub(r"[^\w]", "", w) for w in words if re.sub(r"[^\w]", "", w)),
            "n": limit,
        },
    ).mappings()
    return [dict(r) for r in rows]


def _quick_definition(message: str) -> Candidate | None:
    """``Term = meaning`` / ``define X as Y`` forms the document extractor does not cover."""
    m = re.match(
        r"^\s*(?:define|definition:?)\s+(?P<t>.{1,60}?)\s+as\s+(?P<d>.{8,})$", message, re.IGNORECASE
    )
    if m:
        term, definition = m.group("t"), m.group("d")
        return Candidate("glossary_term", term.strip(" '\""), definition.strip(), message, confidence=0.7)
    return None


def _rule_prefixed(message: str) -> Candidate | None:
    m = re.match(
        r"^\s*(rule|process|calculation|faq|q)\s*:\s*(?P<body>.+)$", message, re.IGNORECASE | re.DOTALL
    )
    if not m:
        return None
    label, body = m.group(1).lower(), m.group("body").strip()
    if label == "process":
        steps = [s.strip(" -•") for s in re.split(r"\n|;|\bthen\b", body) if s.strip(" -•")]
        name = steps[0][:80] if steps else body[:80]
        return Candidate("process", name, body, message, attributes={"steps": steps[1:] or steps})
    kind = {"rule": "business_rule", "calculation": "calculation"}.get(label, "faq")
    name = " ".join(body.split()[:9])
    if kind == "faq":
        q, _, a = body.partition("?")
        return Candidate("faq", (q + "?")[:200], a.strip() or body, message, attributes={"question": q + "?"})
    return Candidate(
        kind, name, body, message, financial_significance="MEDIUM" if kind == "calculation" else "LOW"
    )


def rule_based_reply(conn: Connection, message: str) -> tuple[str, list[Candidate]]:
    stripped = message.strip()
    if stripped.lower() in {"help", "?", "hi", "hello", "start"}:
        return HELP, []
    candidate = _rule_prefixed(stripped) or _quick_definition(stripped)
    candidates = [candidate] if candidate else extract_candidates(stripped)
    if not candidates and QUESTION.search(stripped):
        hits = search_knowledge(conn, stripped)
        if not hits:
            return (
                "I could not find anything about that in the knowledge base yet. If you know the answer, "
                "tell me and I will capture it for review.",
                [],
            )
        lines = ["Here is what the knowledge base says:"]
        for h in hits:
            status = "approved" if h["status"] == "VERIFIED" else h["status"].lower().replace("_", " ")
            lines.append(f"• **{h['name']}** ({status}): {(h['definition'] or '').strip()[:400]}")
        return "\n".join(lines), []
    if not candidates:
        # A plain statement we could not classify: keep it as a draft note rather than lose it.
        candidates = [
            Candidate(
                "glossary_term" if len(stripped.split()) <= 6 else "faq",
                " ".join(stripped.split()[:9]),
                stripped,
                stripped,
                confidence=0.3,
            )
        ]
        return (
            "I saved that as a draft, but I was not sure what kind of knowledge it is. Open it in the Inbox "
            "to pick the right type, or rephrase, e.g. “X means …”, “Rule: …”, “Y is calculated as …”.",
            candidates,
        )
    return "", candidates


def _summary(drafts: list[NewDraft]) -> str:
    lines = [f"Captured {len(drafts)} draft{'s' if len(drafts) != 1 else ''} for review:"]
    for d in drafts:
        lines.append(f"• {d.content.kind.replace('_', ' ')}: **{d.content.name}**")
    lines.append("Review and send them from the Inbox. Anything else?")
    return "\n".join(lines)


def handle_chat(
    conn: Connection, ctx: RequestContext, req: ChatRequest, assistant: Assistant | None
) -> dict[str, Any]:
    last = next((m.content for m in reversed(req.messages) if m.role == "user"), "").strip()
    mode = "rules"
    reply = ""
    candidates: list[Candidate] = []
    if assistant is not None:
        hits = search_knowledge(conn, last)
        context = "\n".join(f"- {h['name']} [{h['status']}]: {(h['definition'] or '')[:500]}" for h in hits)
        try:
            result = assistant.chat([ChatTurn(m.role, m.content) for m in req.messages[-20:]], context)
            reply, candidates, mode = result.reply, result.items, "ai"
        except AssistantError as exc:
            reply = f"(AI assistant unavailable: {exc}; using the built-in assistant.)\n"
    if mode == "rules":
        rule_reply, candidates = rule_based_reply(conn, last)
        reply += rule_reply

    allowed = {
        r.kind: list(r.allowed_scopes)
        for r in conn.execute(text("SELECT kind, allowed_scopes FROM entity_kind"))
    }
    drafts: list[NewDraft] = []
    for c in candidates:
        kind = c.kind if req.scope in allowed.get(c.kind, []) else "glossary_term"
        drafts.append(
            NewDraft(
                content=DraftContent(
                    kind=kind,
                    scope=req.scope,
                    shared=req.shared,
                    environment_id=req.environment_id if req.scope == "SITE" else None,
                    product_id=req.product_id,
                    name=c.name[:500],
                    definition=c.definition or None,
                    attributes=c.attributes,
                    domain_codes=c.domain_codes or guess_domains(f"{c.name} {c.definition}"),
                    financial_significance=c.financial_significance,  # type: ignore[arg-type]
                    epistemic_class=c.epistemic_class,  # type: ignore[arg-type]
                    verification_basis=Basis.AI_INFERRED if mode == "ai" else None,
                    confidence=c.confidence,
                ),
                excerpt=c.excerpt or last,
            )
        )
    ids = (
        create_drafts(
            conn, ctx, drafts, source="CHAT", batch_ref=f"chat:{req.session_ref}" if req.session_ref else None
        )
        if drafts
        else []
    )
    if drafts and not reply:
        reply = _summary(drafts)
    return {
        "reply": reply.strip(),
        "mode": mode,
        "drafts": [
            {"draft_id": i, "kind": d.content.kind, "name": d.content.name}
            for i, d in zip(ids, drafts, strict=True)
        ],
    }
