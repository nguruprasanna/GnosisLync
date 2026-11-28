"""Rule-based knowledge extraction from text (no AI needed, deterministic, works offline).

Finds glossary entries (``Term: definition`` lines, two-column tables, "X means Y" sentences), business rules
(must / shall / not permitted / if…then), calculations ("calculated as", formulas) and step-by-step processes
(numbered lists under a heading). Every candidate keeps the exact excerpt it came from so a reviewer can
check it against the source. Candidates are proposals only; people curate and approve them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

MAX_CANDIDATES = 300

DOMAIN_KEYWORDS: tuple[tuple[str, str], ...] = (
    (r"\b(loan|lending|arrangement|principal|repayment|instal+ment|arrears|collateral|mortgage)", "LENDING"),
    (r"\b(interest|accru|fee|charge|commission|day[- ]count|capitali[sz])", "INTEREST_FEES"),
    (r"\b(deposit|savings|current account|term deposit|overdraft)", "DEPOSITS"),
    (r"\b(payment|transfer|swift|sepa|clearing|remittance)", "PAYMENTS"),
    (r"\b(general ledger|\bgl\b|ledger|posting|chart of accounts)", "GL"),
    (r"\b(accounting|ifrs|gaap|journal|debit|credit entry)", "ACCOUNTING"),
    (r"\b(reconcil)", "RECON"),
    (r"\b(regulat|basel|compliance|central bank|aml\b|reporting requirement)", "REGULATORY"),
    (r"\b(report)", "REPORTING"),
    (r"\b(customer|kyc|client onboarding|beneficiar)", "CUSTOMER"),
    (r"\b(treasury|fx\b|foreign exchange|money market|liquidity)", "TREASURY"),
    (r"\b(risk|provision|impairment|ecl\b|probability of default)", "RISK"),
    (r"\b(close of business|\bcob\b|batch|job|service)", "RUNTIME"),
)
FINANCIAL_WORDS = re.compile(
    r"\b(interest|fee|charge|balance|amount|principal|rate|posting|ledger|accru|provision|tax|penalty)",
    re.IGNORECASE,
)
RULE_WORDS = re.compile(
    r"\b(must|shall|must not|may not|cannot|is not permitted|are not permitted|is prohibited|"
    r"is required to|are required to|is mandatory|only if|only when|never|always)\b",
    re.IGNORECASE,
)
CALC_WORDS = re.compile(r"\b(calculated as|computed as|calculated by|formula|is derived as)\b", re.IGNORECASE)
DEFINE = re.compile(
    r"^(?:an?\s+|the\s+)?(?P<term>[A-Za-z0-9][\w ./&'()-]{1,60}?)\s+"
    r"(?:is defined as|means|refers to|is known as|stands for|denotes)\s+(?P<def>.{8,})$",
    re.IGNORECASE,
)
GLOSSARY_LINE = re.compile(
    r"^\s*(?:[-*•]\s*)?\**(?P<term>[A-Za-z0-9][\w ./&'()-]{0,60}?)\**\s*"
    r"(?::|\s[\u2013\u2014-]\s)\s*(?P<def>.{8,})$"
)
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(?P<title>.+?)\s*#*\s*$")
NUMBERED = re.compile(r"^\s*(?:\d+[.)]|[a-z][.)]|step\s+\d+[:.)]?)\s+(?P<step>.+)$", re.IGNORECASE)
BULLET = re.compile(r"^\s*[-*•]\s+")
IF_THEN = re.compile(
    r"^(?:if|when|where|whenever)\s+(?P<cond>.+?),\s*(?:then\s+)?(?P<out>.+)$", re.IGNORECASE
)
PROCESS_HEADING = re.compile(
    r"\b(process|procedure|steps|how to|workflow|checklist|runbook)\b", re.IGNORECASE
)
TERM_HEADERS = re.compile(r"^(term|name|field|concept|abbreviation|acronym|word|item|code)s?$", re.IGNORECASE)
DEF_HEADERS = re.compile(r"^(definition|description|meaning|explanation|details?)$", re.IGNORECASE)


@dataclass
class Candidate:
    kind: str
    name: str
    definition: str
    excerpt: str
    attributes: dict[str, Any] = field(default_factory=dict)
    domain_codes: list[str] = field(default_factory=list)
    financial_significance: str = "NONE"
    epistemic_class: str = "FACT"
    confidence: float = 0.6


def guess_domains(text: str) -> list[str]:
    lowered = text.lower()
    found = [code for pattern, code in DOMAIN_KEYWORDS if re.search(pattern, lowered)]
    return sorted(set(found))[:4] or ["GENERAL"]


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("**", "").replace("__", "")).strip(" \t-\u2013\u2014:;")


def _sentence_case(s: str) -> str:
    s = _clean(s)
    return s[:1].upper() + s[1:]


def _short_name(sentence: str, words: int = 9) -> str:
    parts = _clean(re.sub(r"[.!?]+$", "", sentence)).split()
    name = " ".join(parts[:words])
    return (name + "…") if len(parts) > words else name


def _is_term(term: str) -> bool:
    words = term.split()
    return 0 < len(words) <= 8 and not term.lower().startswith(("http", "note", "see ", "e.g", "i.e"))


def _sentences(paragraph: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(\"'])", paragraph) if s.strip()]


@dataclass
class _Block:
    heading: str
    lines: list[str]


def _blocks(text: str) -> list[_Block]:
    blocks: list[_Block] = []
    heading = ""
    current: list[str] = []
    for raw in text.splitlines():
        m = HEADING.match(raw)
        if m:
            if current:
                blocks.append(_Block(heading, current))
            heading, current = _clean(m.group("title")), []
            continue
        if not raw.strip():
            if current:
                blocks.append(_Block(heading, current))
                current = []
            continue
        current.append(raw.rstrip())
    if current:
        blocks.append(_Block(heading, current))
    return blocks


class _Collector:
    def __init__(self) -> None:
        self.items: list[Candidate] = []
        self._seen: set[tuple[str, str]] = set()

    def add(self, c: Candidate, section: str) -> None:
        key = (c.kind if c.kind != "banking_concept" else "glossary_term", c.name.lower())
        if key in self._seen or len(self.items) >= MAX_CANDIDATES or not c.name:
            return
        self._seen.add(key)
        if section:
            c.attributes.setdefault("section", section)
        if not c.domain_codes:
            steps = " ".join(c.attributes.get("steps", []))
            c.domain_codes = guess_domains(f"{c.name} {c.definition} {steps} {section}")
        self.items.append(c)


def _glossary(term: str, definition: str, excerpt: str, confidence: float) -> Candidate:
    return Candidate(
        kind="glossary_term",
        name=_clean(term),
        definition=_sentence_case(definition),
        excerpt=excerpt.strip(),
        confidence=confidence,
    )


def _table(block: _Block, out: _Collector) -> bool:
    rows = [[_clean(c) for c in line.strip().strip("|").split("|")] for line in block.lines if "|" in line]
    rows = [r for r in rows if not all(re.fullmatch(r":?-{2,}:?|", c) for c in r)]  # markdown separators
    if len(rows) < 2 or len(rows) < len(block.lines) * 0.6:
        return False
    header = rows[0]
    term_col = next((i for i, h in enumerate(header) if TERM_HEADERS.match(h)), None)
    def_col = next((i for i, h in enumerate(header) if DEF_HEADERS.match(h)), None)
    body = rows[1:] if term_col is not None and def_col is not None else rows
    if term_col is None or def_col is None:
        if any(len(r) != 2 for r in rows):
            return False
        term_col, def_col = 0, 1
    for r in body:
        if max(term_col, def_col) < len(r) and _is_term(r[term_col]) and len(r[def_col]) >= 3:
            out.add(_glossary(r[term_col], r[def_col], " | ".join(r), 0.85), block.heading)
    return True


def _process(block: _Block, out: _Collector) -> bool:
    steps = [m.group("step").strip() for line in block.lines if (m := NUMBERED.match(line))]
    if len(steps) < 2 or not (block.heading and PROCESS_HEADING.search(block.heading)):
        return False
    intro = " ".join(_clean(line) for line in block.lines if not NUMBERED.match(line))
    out.add(
        Candidate(
            kind="process",
            name=block.heading,
            definition=intro or f"Procedure: {block.heading}",
            excerpt="\n".join(block.lines),
            attributes={"steps": [_clean(s) for s in steps]},
            confidence=0.7,
        ),
        "",
    )
    return True


def _sentence_candidates(sentence: str, section: str, out: _Collector) -> None:
    s = _clean(sentence)
    if len(s) < 15 or len(s) > 1200:
        return
    if (m := DEFINE.match(s)) and _is_term(m.group("term")):
        out.add(_glossary(m.group("term"), m.group("def"), sentence, 0.7), section)
        return
    if CALC_WORDS.search(s) or re.search(r"\w\s*=\s*[\w(]", s):
        formula = re.split(
            r"calculated as|computed as|calculated by|is derived as|formula\s*:?", s, flags=re.I
        )
        subject = re.split(
            r"\s+(?:is|are)\s+(?:calculated|computed|derived)|\s*=", s, maxsplit=1, flags=re.I
        )[0]
        name = f"{_clean(subject)} calculation" if len(subject.split()) <= 6 else _short_name(s, 8)
        out.add(
            Candidate(
                kind="calculation",
                name=name[:1].upper() + name[1:],
                definition=s,
                excerpt=sentence,
                attributes={"formula": _clean(formula[-1]).rstrip(".")} if len(formula) > 1 else {},
                financial_significance="MEDIUM",
                confidence=0.6,
            ),
            section,
        )
        return
    if RULE_WORDS.search(s) or IF_THEN.match(s):
        attrs: dict[str, Any] = {}
        if m2 := IF_THEN.match(s):
            attrs = {"condition": _clean(m2.group("cond")), "outcome": _clean(m2.group("out")).rstrip(".")}
        out.add(
            Candidate(
                kind="business_rule",
                name=_short_name(s),
                definition=s,
                excerpt=sentence,
                attributes=attrs,
                financial_significance="MEDIUM" if FINANCIAL_WORDS.search(s) else "LOW",
                confidence=0.55,
            ),
            section,
        )


def extract_candidates(text: str) -> list[Candidate]:
    out = _Collector()
    for block in _blocks(text):
        if _table(block, out) or _process(block, out):
            continue
        prose: list[str] = []
        for line in block.lines:
            if (
                (m := GLOSSARY_LINE.match(line))
                and _is_term(m.group("term"))
                and not RULE_WORDS.search(m.group("term"))
            ):
                out.add(_glossary(m.group("term"), m.group("def"), line, 0.75), block.heading)
            elif BULLET.match(line) or NUMBERED.match(line):
                _sentence_candidates(BULLET.sub("", NUMBERED.sub(r"\g<step>", line)), block.heading, out)
            else:
                prose.append(line.strip())
        for sentence in _sentences(" ".join(prose)):
            _sentence_candidates(sentence, block.heading, out)
    return out.items
