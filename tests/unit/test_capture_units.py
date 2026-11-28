"""Unit tests for capture building blocks: extraction, text conversion, storage, passwords, AI adapter."""

from __future__ import annotations

import io
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import docx
import pytest

from gnosis.accounts.passwords import check_strength, hash_password, verify_password
from gnosis.capture.chat import _quick_definition, _rule_prefixed
from gnosis.capture.drafts import DraftContent, slug
from gnosis.context import Principal
from gnosis.discovery.sql import normalise_url
from gnosis.ingestion import llm
from gnosis.ingestion.extract import extract_candidates, guess_domains
from gnosis.ingestion.text import UnsupportedDocument, extract_text, mime_for
from gnosis.storage import ObjectStore, SecretStore, SecretStoreError

pytestmark = [pytest.mark.unit]

SAMPLE = """# Lending glossary

Principal outstanding: The amount of a loan still owed, excluding interest and fees.
- **Arrears** – Amounts past their due date and unpaid.
Value date means the date from which interest starts to accrue on a movement.

| Term | Definition |
|------|------------|
| EIR | Effective interest rate used for amortised cost |
| DPD | Days past due on the oldest unpaid instalment |

## Interest rules
Interest is calculated as principal * rate * days / 360 for all commercial loans.
If a repayment falls on a holiday, the due date moves to the next working day.
Loans above 1,000,000 EUR must be approved by the credit committee.
The bank was founded in 1890.

## Month-end close procedure
The operations team runs these steps.
1. Freeze postings
2. Run accrual batch
3. Reconcile GL to sub-ledger
"""


def test_rule_based_extraction_finds_each_kind() -> None:
    found = {(c.kind, c.name) for c in extract_candidates(SAMPLE)}
    assert ("glossary_term", "Principal outstanding") in found
    assert ("glossary_term", "Arrears") in found
    assert ("glossary_term", "Value date") in found
    assert ("glossary_term", "EIR") in found and ("glossary_term", "DPD") in found
    assert ("calculation", "Interest calculation") in found
    assert ("process", "Month-end close procedure") in found
    rules = [c for c in extract_candidates(SAMPLE) if c.kind == "business_rule"]
    assert len(rules) == 2
    holiday = next(r for r in rules if "holiday" in r.definition)
    assert holiday.attributes["condition"] == "a repayment falls on a holiday"
    assert not any("1890" in c.definition for c in extract_candidates(SAMPLE))
    process = next(c for c in extract_candidates(SAMPLE) if c.kind == "process")
    assert process.attributes["steps"] == [
        "Freeze postings",
        "Run accrual batch",
        "Reconcile GL to sub-ledger",
    ]
    assert "GL" in process.domain_codes


def test_extraction_dedupes_and_handles_plain_tables() -> None:
    text = "A | first meaning here\nB | second meaning here\nA | duplicate\n\nCalc: x = y * 2 when needed."
    names = [c.name for c in extract_candidates(text)]
    assert names.count("A") == 1 and "B" in names
    assert extract_candidates("") == []
    assert guess_domains("nothing relevant") == ["GENERAL"]
    assert guess_domains("loan interest payments") == ["INTEREST_FEES", "LENDING", "PAYMENTS"]


def test_text_extraction_formats() -> None:
    assert "Hello" in extract_text("a.md", b"# Hello").text
    assert extract_text("a.csv", b"term,definition\nEIR,rate\n").text == "term | definition\nEIR | rate"
    assert extract_text("a.tsv", b"a\tb\n").text == "a | b"
    html = extract_text(
        "a.html",
        b"<h1>Title</h1><script>x()</script><p>Body &amp; more</p><table><tr><td>a</td><td>b</td></tr></table>",
    )
    assert (
        "# Title" in html.text
        and "Body & more" in html.text
        and "x()" not in html.text
        and "| a" in html.text
    )
    assert json.loads(extract_text("a.json", b'{"a": 1}').text) == {"a": 1}
    assert extract_text("a.txt", "café".encode("cp1252")).text == "café"
    with pytest.raises(UnsupportedDocument):
        extract_text("a.json", b"{oops")
    with pytest.raises(UnsupportedDocument):
        mime_for("a.exe")
    with pytest.raises(UnsupportedDocument):
        extract_text("a.pdf", b"not a pdf")
    with pytest.raises(UnsupportedDocument):
        extract_text("a.docx", b"not a docx")


def test_docx_and_pdf_extraction() -> None:
    d = docx.Document()
    d.add_heading("Glossary", level=1)
    d.add_paragraph("Nostro: our account at another bank.")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Term", "Definition"
    t.cell(1, 0).text, t.cell(1, 1).text = "EIR", "Effective interest rate"
    buf = io.BytesIO()
    d.save(buf)
    text = extract_text("g.docx", buf.getvalue()).text
    assert "# Glossary" in text and "EIR | Effective interest rate" in text
    pdf = _tiny_pdf("Arrears means unpaid instalments.")
    out = extract_text("a.pdf", pdf)
    assert out.pages == 1 and "Arrears" in out.text


def _tiny_pdf(line: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({line}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
    return out.getvalue()


def test_object_store(tmp_path: Path) -> None:
    store = ObjectStore(tmp_path)
    key, sha = store.put(b"hello", ".txt")
    assert store.put(b"hello", ".txt") == (key, sha)
    assert store.get(key) == b"hello" and store.exists(key)
    with pytest.raises(ValueError, match="not a local"):
        store.get("s3://x")
    with pytest.raises(ValueError, match="escapes"):
        store.get("file://objects/../../etc/passwd")


def test_secret_store(tmp_path: Path) -> None:
    store = SecretStore(tmp_path, "a-passphrase-that-is-long-enough-for-us")
    ref = store.put("postgresql://u:p@h/db")
    assert ref.startswith("vault://local/") and store.get(ref) == "postgresql://u:p@h/db"
    assert (tmp_path / "secrets" / ref.rsplit("/", 1)[1]).read_bytes() != b"postgresql://u:p@h/db"
    with pytest.raises(SecretStoreError, match="cannot be decrypted"):
        SecretStore(tmp_path, "another-passphrase-that-is-long-enough").get(ref)
    with pytest.raises(SecretStoreError, match="not found"):
        store.get("vault://local/abc123")
    with pytest.raises(SecretStoreError, match="invalid"):
        store.get("vault://local/../x")
    with pytest.raises(SecretStoreError, match="unsupported"):
        store.get("vault://kv/x")
    with pytest.raises(SecretStoreError, match="not configured"):
        SecretStore(tmp_path, None).put("x")
    with pytest.raises(SecretStoreError, match="32 characters"):
        SecretStore(tmp_path, "short")
    from cryptography.fernet import Fernet

    assert SecretStore(tmp_path, Fernet.generate_key().decode()).put("x")


def test_passwords() -> None:
    h = hash_password("a-long-password")
    assert verify_password("a-long-password", h) and not verify_password("other", h)
    assert not verify_password("x", "bcrypt$1$2$3$4$5") and not verify_password("x", "garbage")
    with pytest.raises(ValueError):
        check_strength("short")


def test_draft_content_helpers() -> None:
    c = DraftContent(kind="business_rule", name="Fees: monthly!", scope="SITE", environment_id=uuid.uuid4(),
                     domain_codes=[" lending ", "LENDING", ""], attributes={"a": "", "b": 1})  # fmt: skip
    assert c.key() == "site:business_rule:fees-monthly" and c.domain_codes == ["LENDING"]
    assert c.attributes == {"b": 1}
    assert c.effective_materiality() == "SEMANTIC"
    assert (
        DraftContent(kind="faq", name="x", financial_significance="HIGH").effective_materiality()
        == "FINANCIAL"
    )
    assert DraftContent(kind="faq", name="x").effective_materiality() == "DESCRIPTIVE"
    assert DraftContent(kind="faq", name="x", materiality="COSMETIC").effective_materiality() == "COSMETIC"
    assert slug("***") == "item"


def test_chat_quick_patterns() -> None:
    assert _quick_definition("define EIR as effective interest rate") is not None
    assert _quick_definition("hello") is None
    rule = _rule_prefixed("Rule: fees are charged monthly")
    assert rule is not None and rule.kind == "business_rule"
    faq = _rule_prefixed("Q: who signs?")
    assert faq is not None and faq.kind == "faq" and faq.definition == "who signs?"
    assert _rule_prefixed("nothing here") is None


def test_normalise_url() -> None:
    assert normalise_url("postgres://u:p@h:5432/d") == "postgresql+psycopg://u:p@h:5432/d"
    for bad in ("mysql://u@h/d", "sqlite:///etc/passwd", "::not a url::"):
        with pytest.raises(ValueError):
            normalise_url(bad)


def test_principal_id_is_account_id_for_local_accounts() -> None:
    uid = uuid.uuid4()
    assert Principal(subject="user:x", tenant_ids=frozenset(), user_id=uid).principal_id == uid


# ------------------------------------------------------------------------------------------------ AI adapter
class _FakeMessages:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = replies
        self.requests: list[dict[str, Any]] = []

    def create(self, **kw: Any) -> Any:
        self.requests.append(kw)
        return self.replies.pop(0)


def _reply(payload: Any, stop: str = "end_turn") -> Any:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="text", text=text)])


ITEM = {
    "kind": "process", "name": "Close", "definition": "d", "domain_codes": [], "financial_significance": "LOW",
    "epistemic_class": "FACT", "excerpt": "e",
    "attributes": [{"key": "steps", "value": "a\nb"}, {"key": "", "value": "x"}, {"key": "owner", "value": "ops"}],
}  # fmt: skip


def test_anthropic_assistant_extract_and_chat() -> None:
    msgs = _FakeMessages([
        _reply({"items": [ITEM, {**ITEM, "kind": "nonsense"}, {**ITEM, "name": " "}]}),
        _reply({"reply": "ok", "items": []}),
    ])  # fmt: skip
    client = SimpleNamespace(beta=SimpleNamespace(messages=msgs))
    a = llm.AnthropicAssistant("claude-opus-5-5", client=client)
    items = a.extract("text", "title")
    assert len(items) == 1 and items[0].attributes == {"steps": ["a", "b"], "owner": "ops"}
    assert items[0].domain_codes == ["GENERAL"]
    req = msgs.requests[0]
    assert req["model"] == "claude-opus-5-5" and req["output_config"]["format"]["type"] == "json_schema"
    assert req["fallbacks"] == "default"
    result = a.chat([llm.ChatTurn("user", "hi"), llm.ChatTurn("assistant", " ")], "ctx")
    assert result.reply == "ok" and len(msgs.requests[1]["messages"]) == 1


@pytest.mark.parametrize(("reply", "match"), [
    (_reply({}, "refusal"), "declined"), (_reply({}, "max_tokens"), "cut off"), (_reply("{bad"), "valid JSON"),
])  # fmt: skip
def test_anthropic_assistant_errors(reply: Any, match: str) -> None:
    a = llm.AnthropicAssistant(
        "m", client=SimpleNamespace(beta=SimpleNamespace(messages=_FakeMessages([reply])))
    )
    with pytest.raises(llm.AssistantError, match=match):
        a.extract("t", "x")


def test_make_assistant(monkeypatch: pytest.MonkeyPatch) -> None:
    assert llm.make_assistant("none", "m") is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    assert isinstance(llm.make_assistant("anthropic", "m"), llm.AnthropicAssistant)

    def boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError("no credentials")

    monkeypatch.setattr(llm.anthropic, "Anthropic", boom)
    assert llm.make_assistant("anthropic", "m") is None
