"""Optional AI assistance (Claude) for document extraction and the capture chat.

Off by default (``GNOSIS_LLM_PROVIDER=none``): the rule-based extractor and guided chat need no external
service. With ``anthropic`` the assistant proposes candidates; they are always marked ``AI_INFERRED`` and go
through the same human review as everything else. Documents whose licence forbids external LLM processing
never reach this module (checked by the caller).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import anthropic

from gnosis.ingestion.extract import Candidate, guess_domains

log = logging.getLogger(__name__)

KINDS = [
    "glossary_term",
    "banking_concept",
    "business_rule",
    "calculation",
    "process",
    "site_rule",
    "regulation",
    "faq",
]
CHUNK_CHARS = 40_000
MAX_CHUNKS = 8

_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": KINDS},
        "name": {"type": "string"},
        "definition": {"type": "string"},
        "domain_codes": {"type": "array", "items": {"type": "string"}},
        "financial_significance": {"type": "string", "enum": ["NONE", "LOW", "MEDIUM", "HIGH"]},
        "epistemic_class": {"type": "string", "enum": ["FACT", "INTERPRETATION", "ASSUMPTION"]},
        "attributes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"key": {"type": "string"}, "value": {"type": "string"}},
                "required": ["key", "value"],
                "additionalProperties": False,
            },
        },
        "excerpt": {"type": "string"},
    },
    "required": [
        "kind",
        "name",
        "definition",
        "domain_codes",
        "financial_significance",
        "epistemic_class",
        "attributes",
        "excerpt",
    ],
    "additionalProperties": False,
}
EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": _ITEM_SCHEMA}},
    "required": ["items"],
    "additionalProperties": False,
}
CHAT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"reply": {"type": "string"}, "items": {"type": "array", "items": _ITEM_SCHEMA}},
    "required": ["reply", "items"],
    "additionalProperties": False,
}

GUIDANCE = """You help a bank capture knowledge for GnosisLync, a governed banking knowledge base.
Knowledge kinds: glossary_term (a term and its meaning), banking_concept (business concept), business_rule
(what must/must not happen, with condition and outcome), calculation (formula, inputs, day count, rounding),
process (ordered steps), site_rule (how this bank's system is configured), regulation, faq (question with
agreed answer in the definition).
Domain codes: GENERAL, LENDING, DEPOSITS, PAYMENTS, INTEREST_FEES, GL, ACCOUNTING, RECON, REGULATORY,
REPORTING, TREASURY, CUSTOMER, RISK, DATA, RUNTIME.
financial_significance: HIGH if a mistake changes money amounts or postings materially, MEDIUM if it affects
figures or balances, LOW for minor operational effects, NONE for purely descriptive knowledge.
Use attributes for structured details (e.g. formula, inputs, day_count, condition, outcome, steps, synonyms).
Only propose knowledge that is actually stated; never invent facts. excerpt must quote the supporting text
verbatim. Everything you propose is reviewed by bank specialists before it is accepted."""


@dataclass
class ChatTurn:
    role: str  # "user" | "assistant"
    content: str


@dataclass
class ChatResult:
    reply: str
    items: list[Candidate] = field(default_factory=list)


class Assistant(Protocol):
    def extract(self, text: str, title: str) -> list[Candidate]: ...

    def chat(self, history: list[ChatTurn], context: str) -> ChatResult: ...


def _candidates(items: list[dict[str, Any]]) -> list[Candidate]:
    out: list[Candidate] = []
    for it in items:
        attrs: dict[str, Any] = {}
        for pair in it.get("attributes", []):
            key, value = str(pair.get("key", "")).strip(), str(pair.get("value", "")).strip()
            if key and value:
                attrs[key] = [v.strip() for v in value.split("\n") if v.strip()] if key == "steps" else value
        name = str(it.get("name", "")).strip()[:500]
        if not name or it.get("kind") not in KINDS:
            continue
        domains = [d for d in it.get("domain_codes", []) if isinstance(d, str)]
        out.append(
            Candidate(
                kind=it["kind"],
                name=name,
                definition=str(it.get("definition", "")).strip(),
                excerpt=str(it.get("excerpt", "")).strip(),
                attributes=attrs,
                domain_codes=domains or guess_domains(name),
                financial_significance=it.get("financial_significance", "NONE"),
                epistemic_class=it.get("epistemic_class", "FACT"),
                confidence=0.7,
            )
        )
    return out


class AnthropicAssistant:
    """Claude via the official SDK, with structured JSON output and server-side refusal fallback."""

    def __init__(self, model: str, client: Any | None = None) -> None:
        if client is None:
            client = anthropic.Anthropic()
        self._client: Any = client
        self._model = model

    def _call(self, system: str, messages: list[dict[str, str]], schema: dict[str, Any]) -> dict[str, Any]:
        response = self._client.beta.messages.create(
            model=self._model,
            max_tokens=16000,
            system=system,
            messages=messages,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            raise AssistantError("the AI model declined this request")
        if response.stop_reason == "max_tokens":
            raise AssistantError("the AI response was cut off; try a smaller document")
        text = next((b.text for b in response.content if getattr(b, "type", None) == "text"), "")
        try:
            data: dict[str, Any] = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AssistantError("the AI response was not valid JSON") from exc
        return data

    def extract(self, text: str, title: str) -> list[Candidate]:
        out: list[Candidate] = []
        chunks = [text[i : i + CHUNK_CHARS] for i in range(0, len(text), CHUNK_CHARS)][:MAX_CHUNKS]
        for n, chunk in enumerate(chunks, 1):
            data = self._call(
                GUIDANCE,
                [
                    {
                        "role": "user",
                        "content": f"Document: {title} (part {n} of {len(chunks)})\n\n<document>\n{chunk}\n"
                        "</document>\n\nExtract the banking knowledge this part states.",
                    }
                ],
                EXTRACT_SCHEMA,
            )
            out.extend(_candidates(data.get("items", [])))
        return out

    def chat(self, history: list[ChatTurn], context: str) -> ChatResult:
        system = (
            GUIDANCE
            + "\n\nYou are chatting with a bank employee. When they state knowledge, capture it as items and "
            "confirm briefly what you captured; ask a short follow-up question when something important is "
            "missing (e.g. day count for an interest calculation). When they ask a question, answer only "
            "from the existing knowledge below and say when it is not there. Return no items for questions."
            f"\n\n<existing_knowledge>\n{context or '(nothing relevant found)'}\n</existing_knowledge>"
        )
        messages = [{"role": t.role, "content": t.content} for t in history if t.content.strip()]
        data = self._call(system, messages, CHAT_SCHEMA)
        return ChatResult(reply=str(data.get("reply", "")), items=_candidates(data.get("items", [])))


class AssistantError(RuntimeError):
    pass


def make_assistant(provider: str, model: str) -> Assistant | None:
    if provider != "anthropic":
        return None
    try:
        return AnthropicAssistant(model)
    except Exception as exc:  # missing credentials etc.: fall back to rule-based capture
        log.warning("AI assistant unavailable, using rule-based capture: %s", exc)
        return None
