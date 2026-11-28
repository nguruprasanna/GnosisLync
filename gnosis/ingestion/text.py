"""Plain-text extraction from uploaded documents (stage 1 of docs/architecture/06).

Supported: PDF, Word (.docx), Markdown, plain text, CSV/TSV, HTML, JSON. Tables in Word documents and
CSV files are rendered as ``cell | cell`` lines so the extractors can recognise term/definition tables.
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import PurePath

import docx
from docx.opc.exceptions import PackageNotFoundError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

SUPPORTED = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".html": "text/html",
    ".htm": "text/html",
    ".json": "application/json",
}


class UnsupportedDocument(ValueError):
    pass


@dataclass(frozen=True)
class ExtractedText:
    text: str
    mime_type: str
    pages: int | None = None


def mime_for(filename: str) -> str:
    ext = PurePath(filename).suffix.lower()
    if ext not in SUPPORTED:
        raise UnsupportedDocument(
            f"unsupported file type {ext or '(none)'}; supported: {', '.join(sorted(SUPPORTED))}"
        )
    return SUPPORTED[ext]


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")  # pragma: no cover - latin-1 always decodes


class _HTMLText(HTMLParser):
    BLOCK = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "table"})

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip += 1
        elif tag in {"h1", "h2", "h3"}:
            self.parts.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def _rows_to_lines(rows: list[list[str]]) -> str:
    return "\n".join(" | ".join(c.strip() for c in row) for row in rows if any(c.strip() for c in row))


def extract_text(filename: str, data: bytes) -> ExtractedText:
    mime = mime_for(filename)
    ext = PurePath(filename).suffix.lower()
    if ext == ".pdf":
        try:
            reader = PdfReader(io.BytesIO(data))
            pages = [p.extract_text() or "" for p in reader.pages]
        except (PdfReadError, ValueError, KeyError) as exc:
            raise UnsupportedDocument(f"cannot read PDF: {exc}") from exc
        return ExtractedText("\n\n".join(pages), mime, len(pages))
    if ext == ".docx":
        try:
            doc = docx.Document(io.BytesIO(data))
        except (PackageNotFoundError, ValueError, KeyError, zipfile.BadZipFile) as exc:
            raise UnsupportedDocument(f"cannot read Word document: {exc}") from exc
        parts: list[str] = []
        for para in doc.paragraphs:
            style = (para.style.name or "").lower() if para.style is not None else ""
            if style.startswith("heading") and para.text.strip():
                level = re.sub(r"\D", "", style) or "1"
                parts.append("#" * min(int(level), 6) + " " + para.text.strip())
            else:
                parts.append(para.text)
        for table in doc.tables:
            parts.append(_rows_to_lines([[cell.text for cell in row.cells] for row in table.rows]))
        return ExtractedText("\n".join(parts), mime)
    text = _decode(data)
    if ext in {".csv", ".tsv"}:
        dialect = "excel-tab" if ext == ".tsv" else "excel"
        return ExtractedText(_rows_to_lines(list(csv.reader(io.StringIO(text), dialect=dialect))), mime)
    if ext in {".html", ".htm"}:
        parser = _HTMLText()
        parser.feed(text)
        return ExtractedText(html.unescape("".join(parser.parts)), mime)
    if ext == ".json":
        try:
            return ExtractedText(json.dumps(json.loads(text), indent=2, ensure_ascii=False), mime)
        except json.JSONDecodeError as exc:
            raise UnsupportedDocument(f"invalid JSON: {exc}") from exc
    return ExtractedText(text, mime)
