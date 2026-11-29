"""Temenos Transact on TAFJ with a PostgreSQL database: read how an installation stores its data.

This adapter only produces snapshots (import-linter: no access to knowledge, review or retrieval). It reads
metadata only, in a read-only session:

* the catalogue (``pg_class``, ``pg_attribute``, ``pg_get_viewdef``): table and view names, the storage type
  of the ``xmlrecord`` column (jsonb or XML), company mnemonics;
* ``F_STANDARD_SELECTION`` (SS), the self-describing dictionary of every application, for the applications
  asked for, and ``F_PGM_FILE`` (PGM.FILE) to find the core (EB) applications when none are asked for.

It never selects rows from application data tables such as ``FBNK_ACCOUNT``: the only tables it reads rows
from are these two dictionary tables (``_select_meta`` refuses anything else). The record format (JSON or
XML) is configured per source; the catalogue type is only reported when it disagrees.

Facts observed on a TAFJ R25 PostgreSQL installation (JSON storage):

* tables ``F<MNE>_<FILE>`` (company mnemonic, e.g. BNK) or ``F_<FILE>``; dots in the file name become
  underscores. Each has ``recid`` (the record id) and ``xmlrecord`` (jsonb; XML in older releases);
* a JSON record maps SS field numbers (as strings) to values: a string for a single value, an array for a
  multi-value field, an array of arrays for sub-valued fields such as LOCAL.REF; plus a ``col_counter`` key;
* views ``V_<TABLE>`` expose one column per field: ``xmlrecord->>'n'`` (single value),
  ``(xmlrecord->'n')->>0`` (first value of a multi-value field), ``xmlrecord->'n'`` (all values),
  ``((xmlrecord->'20')->k)->>0`` (local reference k+1) and ``tafj*()`` functions for I-descriptors.

The XML layout (``<row id=".."><c1>..</c1><c3 m="2">..</c3></row>``) was not observed on a real installation
and is marked [VERIFY-T24].
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from sqlalchemy import Connection, create_engine, text

SS_TABLE = "F_STANDARD_SELECTION"
PGM_TABLE = "F_PGM_FILE"
METADATA_TABLES = frozenset({SS_TABLE, PGM_TABLE})
CORE_PRODUCT = "EB"
# PGM.FILE types that are applications with records (not routines, batch jobs or enquiries).
APPLICATION_TYPES = frozenset({"H", "U", "L", "T", "W"})
DEFAULT_CORE_LIMIT = 300
MAX_RECORD_BYTES = 1_000_000
XML_VERIFY = "[VERIFY-T24]"

# SS field numbers. USR.* fields sit 14 positions after their SYS.* equivalent (15 USR.FIELD.NAME ...).
SYS_FIELDS = {
    "name": 1,
    "type": 2,
    "field_no": 3,
    "conversion": 5,
    "display_format": 6,
    "single_multi": 10,
    "related_file": 14,
}
USR_OFFSET = 14
LOCAL_REF = re.compile(r"^LOCAL\.REF\s*<\s*1\s*,\s*(\d+)\s*>$", re.IGNORECASE)

Multiplicity = Literal["SINGLE", "MULTI", "SUB"]
Storage = Literal["JSON", "XML", "UNKNOWN"]


class AdapterError(ValueError):
    """A request the adapter refuses, with a stable ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


# ----------------------------------------------------------------------------------------------- records
def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _parse_xml(raw: str) -> ET.Element:
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", raw, re.IGNORECASE):
        raise AdapterError("RECORD_REFUSED", "XML with a DOCTYPE or ENTITY declaration is not accepted")
    try:
        return ET.fromstring(raw)  # noqa: S314 - DOCTYPE/ENTITY refused above; size capped by callers
    except ET.ParseError as exc:
        raise AdapterError("RECORD_INVALID", f"not a valid XML record: {exc}") from exc


MAX_POSITION = 100_000


def _position(value: str) -> int:
    """A 1-based value / sub-value position from an XML attribute."""
    if not value.isdigit() or not 1 <= int(value) <= MAX_POSITION:
        raise AdapterError("RECORD_INVALID", f"invalid value position {value[:20]!r}")
    return int(value)


def _xml_record(raw: str) -> tuple[str | None, dict[str, Any]]:
    """TAFJ XML record → (id, {field number: value | [values] | [[sub-values]]}). [VERIFY-T24]"""
    root = _parse_xml(raw)
    values: dict[str, dict[int, dict[int, str]]] = {}
    for child in root:
        m = re.fullmatch(r"c(\d+)", child.tag)
        if m is None:
            continue
        mv, sv = _position(child.get("m", "1")), _position(child.get("s", "1"))
        values.setdefault(m.group(1), {}).setdefault(mv, {})[sv] = child.text or ""
    out: dict[str, Any] = {}
    for no, by_mv in values.items():
        if any(len(svs) > 1 or 1 not in svs for svs in by_mv.values()):
            out[no] = [[svs[k] for k in sorted(svs)] for _, svs in sorted(by_mv.items())]
        elif len(by_mv) > 1 or 1 not in by_mv:
            out[no] = [svs[1] for _, svs in sorted(by_mv.items())]
        else:
            out[no] = by_mv[1][1]
    return root.get("id"), out


def record_fields(raw: Any) -> tuple[Storage, str | None, dict[str, Any]]:
    """Normalise a stored or pasted record (jsonb dict, JSON text or XML text) to field number → value."""
    if isinstance(raw, dict):
        return "JSON", None, {str(k): v for k, v in raw.items()}
    if not isinstance(raw, str):
        raise AdapterError("RECORD_INVALID", "a record is a JSON object or an XML document")
    if len(raw.encode()) > MAX_RECORD_BYTES:
        raise AdapterError("RECORD_TOO_LARGE", f"records are limited to {MAX_RECORD_BYTES} bytes")
    body = raw.strip()
    if body.startswith("{"):
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise AdapterError("RECORD_INVALID", f"not a valid JSON record: {exc.msg}") from exc
        except RecursionError as exc:
            raise AdapterError("RECORD_INVALID", "the JSON record is nested too deeply") from exc
        if not isinstance(parsed, dict):
            raise AdapterError("RECORD_INVALID", "a JSON record is an object")
        return "JSON", None, {str(k): v for k, v in parsed.items()}
    if body.startswith("<"):
        rec_id, fields = _xml_record(body)
        return "XML", rec_id, fields
    raise AdapterError("RECORD_INVALID", "paste a JSON object or an XML record")


# ----------------------------------------------------------------------------------------------- SS
@dataclass(frozen=True)
class SsField:
    """One field definition from STANDARD.SELECTION."""

    name: str
    field_class: Literal["SYS", "USR"]
    sys_type: str
    field_no: str
    conversion: str | None = None
    display_format: str | None = None
    single_multi: str | None = None
    related_file: str | None = None

    @property
    def number(self) -> int | None:
        return int(self.field_no) if self.field_no.isdigit() else None

    @property
    def local_ref_position(self) -> int | None:
        m = LOCAL_REF.match(self.field_no)
        return int(m.group(1)) if m else None


def parse_ss_record(record: Any) -> list[SsField]:
    """The SYS and USR field definitions of one SS record (JSON or XML)."""
    _, _, values = record_fields(record)
    out: list[SsField] = []
    classes: tuple[tuple[Literal["SYS", "USR"], int], ...] = (("SYS", 0), ("USR", USR_OFFSET))
    for field_class, offset in classes:
        cols = {k: _as_list(values.get(str(no + offset))) for k, no in SYS_FIELDS.items()}
        for i, raw_name in enumerate(cols["name"]):
            name = str(raw_name or "").strip()
            if not name:
                continue

            def at(key: str, i: int = i, cols: dict[str, list[Any]] = cols) -> str | None:
                vals = cols[key]
                v = vals[i] if i < len(vals) else None
                if isinstance(v, list):  # a sub-valued definition: keep the first sub-value
                    v = v[0] if v else None
                s = str(v).strip() if v is not None else ""
                return s or None

            out.append(
                SsField(
                    name=name,
                    field_class=field_class,
                    sys_type=(at("type") or "D").upper(),
                    field_no=at("field_no") or "",
                    conversion=at("conversion"),
                    display_format=at("display_format"),
                    single_multi=(at("single_multi") or "").upper() or None,
                    related_file=at("related_file"),
                )
            )
    return out


# ----------------------------------------------------------------------------------------------- views
@dataclass(frozen=True)
class ViewColumn:
    """How one view column reads the stored record."""

    column: str
    field_no: int | None = None  # 0 = the record id (recid)
    mv: int | None = None  # 1-based value position (None: the whole field)
    sv: int | None = None  # 1-based local reference / sub-value position
    whole: bool = False  # the column returns all values (an array)
    function: str | None = None  # I-descriptor function (tafj*)
    expression: str = ""


_CAST = re.compile(
    r"::\s*(?:\"[^\"]+\"|character\s+varying|double\s+precision|"
    r"timestamp(?:\s+with(?:out)?\s+time\s+zone)?|[a-z_]\w*)(?:\(\d+(?:,\s*\d+)?\))?(?:\[\])?",
    re.IGNORECASE,
)
_REC = r"(?:[A-Za-z_][\w$]*\.)?\"?xmlrecord\"?"
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rf"^{_REC}->>'(\d+)'$", re.IGNORECASE), "single"),
    (re.compile(rf"^\(?{_REC}->'(\d+)'\)?->>(\d+)$", re.IGNORECASE), "value"),
    (re.compile(rf"^{_REC}->'(\d+)'$", re.IGNORECASE), "whole"),
    (re.compile(rf"^\(\(?{_REC}->'(\d+)'\)?->(\d+)\)->>(\d+)$", re.IGNORECASE), "sub"),
    (re.compile(rf"^\(?{_REC}->'(\d+)'\)?->(\d+)$", re.IGNORECASE), "subwhole"),
]
_RECID = re.compile(r"^(?:[A-Za-z_][\w$]*\.)?\"?recid\"?$", re.IGNORECASE)
_FUNCTION = re.compile(r"^(?:[A-Za-z_][\w$]*\.)?(\w*tafj\w*)\s*\(", re.IGNORECASE)
_ALIAS = re.compile(r"\s+AS\s+(\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*)\s*$", re.IGNORECASE)


def _split_top_level(sql: str) -> list[str]:
    parts: list[str] = []
    depth, quote, start = 0, "", 0
    for i, ch in enumerate(sql):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(sql[start:i])
            start = i + 1
    parts.append(sql[start:])
    return [p.strip() for p in parts if p.strip()]


def _strip_outer(expr: str) -> str:
    while expr.startswith("(") and expr.endswith(")"):
        depth = 0
        for i, ch in enumerate(expr):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and i < len(expr) - 1:
                return expr
        expr = expr[1:-1].strip()
    return expr


def _select_list(viewdef: str) -> str:
    body = viewdef.strip().rstrip(";")
    m = re.match(r"^\s*SELECT\s+(.*)$", body, re.IGNORECASE | re.DOTALL)
    if m is None:
        raise AdapterError("VIEW_UNSUPPORTED", "the view definition is not a SELECT")
    rest = m.group(1)
    depth, quote = 0, ""
    for i, ch in enumerate(rest):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and re.match(r"\sFROM\s", rest[i : i + 6], re.IGNORECASE):
            return rest[:i]
    return rest


def parse_column(item: str) -> ViewColumn:  # noqa: PLR0911 - one return per column shape
    """Classify one select-list item of a TAFJ view."""
    m = _ALIAS.search(item)
    alias = m.group(1).strip('"').replace('""', '"') if m else item.strip()
    expr = item[: m.start()].strip() if m else item.strip()
    norm = _strip_outer(re.sub(r"\s+", "", _CAST.sub("", expr)))
    if _RECID.match(norm):
        return ViewColumn(alias, field_no=0, expression=expr)
    fn = _FUNCTION.match(norm)
    if fn:
        return ViewColumn(alias, function=fn.group(1).lower(), expression=expr)
    for pattern, shape in _PATTERNS:
        p = pattern.match(norm)
        if p is None:
            continue
        no = int(p.group(1))
        if shape == "single":
            return ViewColumn(alias, field_no=no, expression=expr)
        if shape == "value":
            return ViewColumn(alias, field_no=no, mv=int(p.group(2)) + 1, expression=expr)
        if shape == "whole":
            return ViewColumn(alias, field_no=no, whole=True, expression=expr)
        if shape == "sub":
            return ViewColumn(
                alias, field_no=no, sv=int(p.group(2)) + 1, mv=int(p.group(3)) + 1, expression=expr
            )
        return ViewColumn(alias, field_no=no, sv=int(p.group(2)) + 1, whole=True, expression=expr)
    return ViewColumn(alias, expression=expr)


def parse_viewdef(viewdef: str) -> list[ViewColumn]:
    """Parse ``pg_get_viewdef`` output into one :class:`ViewColumn` per select-list item."""
    return [parse_column(item) for item in _split_top_level(_select_list(viewdef))]


# ----------------------------------------------------------------------------------------------- paths
def json_path(field_no: int, multiplicity: Multiplicity, local_ref_position: int | None = None) -> str:
    base = f'$."{field_no}"'
    if multiplicity == "SINGLE":
        return base
    if multiplicity == "MULTI":
        return f"{base}[*]"
    if local_ref_position is not None:
        return f"{base}[{local_ref_position - 1}][*]"
    return f"{base}[*][*]"


def xml_path(field_no: int, multiplicity: Multiplicity, local_ref_position: int | None = None) -> str:
    """XPath into a TAFJ XML record. [VERIFY-T24]: the XML layout was not observed on a real installation."""
    if multiplicity == "SUB" and local_ref_position is not None:
        return f'/row/c{field_no}[@s="{local_ref_position}"]'
    return f"/row/c{field_no}"


# ----------------------------------------------------------------------------------------------- fields
@dataclass(frozen=True)
class Mismatch:
    kind: Literal["MISSING_IN_VIEW", "MISSING_IN_SS", "MULTIPLICITY", "NAME"]
    field: str
    detail: str


def _norm(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", name.upper())


def _local_ref_field(ss: list[SsField]) -> int | None:
    for f in ss:
        if f.field_class == "SYS" and f.name.upper() == "LOCAL.REF" and f.number is not None:
            return f.number
    return None


def cross_check(ss: list[SsField], view: list[ViewColumn]) -> list[Mismatch]:  # noqa: PLR0912
    """Compare the SS definitions with how the view reads the record; every disagreement is reported."""
    out: list[Mismatch] = []
    by_no: dict[int, list[ViewColumn]] = {}
    for c in view:
        if c.field_no:
            by_no.setdefault(c.field_no, []).append(c)
    lr_field = _local_ref_field(ss)
    ss_numbers = {f.number for f in ss if f.field_class == "SYS" and f.number is not None}
    lr_positions = {f.local_ref_position for f in ss if f.local_ref_position is not None}
    for f in ss:
        if f.field_class == "SYS" and f.number and f.sys_type == "D":
            cols = by_no.get(f.number, [])
            if not cols:
                out.append(Mismatch("MISSING_IN_VIEW", f.name, f"field {f.number} has no view column"))
                continue
            is_multi = any(c.mv is not None or c.whole or c.sv is not None for c in cols)
            if f.single_multi == "S" and is_multi:
                out.append(Mismatch("MULTIPLICITY", f.name, "SS says single value; the view reads values"))
            elif f.single_multi == "M" and not is_multi:
                out.append(Mismatch("MULTIPLICITY", f.name, "SS says multi-value; the view reads one value"))
            first = next((c for c in cols if not c.whole), cols[0])
            if not _norm(first.column).startswith(_norm(f.name)):
                out.append(Mismatch("NAME", f.name, f"view column {first.column} reads field {f.number}"))
        elif f.local_ref_position is not None:
            hits = [c for c in by_no.get(lr_field or -1, []) if c.sv == f.local_ref_position]
            if not hits:
                out.append(
                    Mismatch(
                        "MISSING_IN_VIEW",
                        f.name,
                        f"local reference {f.local_ref_position} has no view column",
                    )
                )
        elif f.sys_type in {"I", "J"} and not any(_norm(c.column) == _norm(f.name) for c in view):
            out.append(Mismatch("MISSING_IN_VIEW", f.name, f"{f.sys_type}-descriptor has no view column"))
    for no, cols in sorted(by_no.items()):
        if no == lr_field:
            for c in cols:
                if c.sv is not None and c.sv not in lr_positions:
                    out.append(
                        Mismatch("MISSING_IN_SS", c.column, f"local reference {c.sv} is not defined in SS")
                    )
        elif no not in ss_numbers:
            out.append(Mismatch("MISSING_IN_SS", cols[0].column, f"field {no} is not defined in SS"))
    return out


@dataclass(frozen=True)
class T24Field:
    """A field as GnosisLync records it: SS definition plus where to find it in the stored record."""

    application: str
    name: str
    field_class: Literal["SYS", "USR"]
    sys_type: str
    field_no: str
    multiplicity: Multiplicity
    local_ref_position: int | None = None
    conversion: str | None = None
    display_format: str | None = None
    related_file: str | None = None
    expression: str | None = None
    json_path: str | None = None
    xml_path: str | None = None
    view_column: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_fields(application: str, ss: list[SsField], view: list[ViewColumn]) -> list[T24Field]:
    lr_field = _local_ref_field(ss)
    by_no: dict[int, list[ViewColumn]] = {}
    for c in view:
        if c.field_no is not None:
            by_no.setdefault(c.field_no, []).append(c)
    by_name = {_norm(c.column): c for c in view}
    out: list[T24Field] = []
    for f in ss:
        number, position = f.number, f.local_ref_position
        cols: list[ViewColumn] = []
        if position is not None and lr_field is not None:
            number = lr_field
            cols = [c for c in by_no.get(lr_field, []) if c.sv == position]
        elif number is not None:
            cols = by_no.get(number, [])
        multiplicity: Multiplicity
        if position is not None or any(c.sv is not None for c in cols):
            multiplicity = "SUB"
        elif f.single_multi == "M":
            multiplicity = "MULTI"
        else:
            multiplicity = "SINGLE"
        column = next((c for c in cols if not c.whole), cols[0] if cols else None)
        if column is None and number is None:
            column = by_name.get(_norm(f.name))
        data = number is not None and number > 0
        out.append(
            T24Field(
                application=application,
                name=f.name,
                field_class=f.field_class,
                sys_type=f.sys_type,
                field_no=f.field_no,
                multiplicity=multiplicity,
                local_ref_position=position,
                conversion=f.conversion,
                display_format=f.display_format,
                related_file=f.related_file,
                expression=f.field_no if number is None and position is None else None,
                json_path=json_path(number, multiplicity, position) if data and number else None,
                xml_path=xml_path(number, multiplicity, position) if data and number else None,
                view_column=column.column if column else None,
            )
        )
    return out


# ----------------------------------------------------------------------------------------------- decode
def decode_record(raw: Any, fields: list[T24Field]) -> dict[str, Any]:
    """Field names and values of one pasted record. Pure: nothing is read from or written to a database."""
    storage, rec_id, values = record_fields(raw)
    names: dict[int, T24Field] = {}
    local_refs: dict[int, T24Field] = {}
    lr_field: int | None = None
    for f in fields:
        if f.local_ref_position is not None:
            local_refs[f.local_ref_position] = f
        elif f.field_no.isdigit() and int(f.field_no) > 0:
            names.setdefault(int(f.field_no), f)
            if f.name.upper() == "LOCAL.REF":
                lr_field = int(f.field_no)
    out: list[dict[str, Any]] = []
    unmapped: list[str] = []
    for key in sorted(values, key=lambda k: (not k.isdigit(), int(k) if k.isdigit() else 0, k)):
        value = values[key]
        if not key.isdigit():
            unmapped.append(key)
            continue
        no = int(key)
        known = names.get(no)
        out.append({"field_no": no, "name": known.name if known else None, "value": value})
        if no == lr_field:
            for pos, lr in sorted(local_refs.items()):
                items = _as_list(value)
                if pos - 1 < len(items):
                    out.append({"field_no": lr.field_no, "name": lr.name, "value": items[pos - 1]})
    return {"format": storage, "id": rec_id, "fields": out, "other_keys": unmapped}


# ----------------------------------------------------------------------------------------------- database
@dataclass(frozen=True)
class Probe:
    """What the catalogue says about a schema. ``catalogue_storage`` is only reported: the record format a
    source uses is configured (see :func:`snapshot_from`), never switched silently."""

    schema: str
    is_t24: bool
    ss_table: str | None
    catalogue_storage: Storage
    company_mnemonics: list[str] = field(default_factory=list)
    pgm_table: str | None = None


def _relations(conn: Connection, schema: str, names: list[str], kinds: str) -> dict[str, str]:
    """Upper-case name → actual relation name, for the given names (case-insensitive)."""
    rows = conn.execute(
        text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND upper(c.relname) = ANY (:names) AND c.relkind::text = ANY (:kinds)"
        ),
        {"s": schema, "names": [n.upper() for n in names], "kinds": list(kinds)},
    )
    return {r[0].upper(): r[0] for r in rows}


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def probe(conn: Connection, schema: str) -> Probe:
    """Is this a TAFJ database? Catalogue storage type and company mnemonics, from the catalogue only."""
    found = _relations(conn, schema, [SS_TABLE, PGM_TABLE], "rpv")
    ss = found.get(SS_TABLE)
    if ss is None:
        return Probe(schema, False, None, "UNKNOWN")
    col_type = conn.execute(
        text(
            "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND c.relname = :t "
            "AND a.attname = 'xmlrecord' AND NOT a.attisdropped"
        ),
        {"s": schema, "t": ss},
    ).scalar()
    storage: Storage = "JSON" if col_type in {"jsonb", "json"} else "XML" if col_type else "UNKNOWN"
    mnemonics = conn.execute(
        text(
            "SELECT DISTINCT upper(substring(c.relname from '^[Ff]([A-Za-z0-9]{3})_')) AS m "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND c.relkind IN ('r', 'p') AND c.relname ~* '^F[A-Z0-9]{3}_' ORDER BY 1"
        ),
        {"s": schema},
    ).scalars()
    return Probe(schema, True, ss, storage, [m for m in mnemonics if m], found.get(PGM_TABLE))


def _select_meta(conn: Connection, p: Probe, table: str | None, sql_tail: str, params: dict[str, Any]) -> Any:
    """The only row reads the adapter makes: from the dictionary tables (STANDARD.SELECTION, PGM.FILE),
    never from application data tables such as FBNK_ACCOUNT."""
    if not p.is_t24 or table is None or table.upper() not in METADATA_TABLES:
        raise AdapterError("NOT_T24_SOURCE", f"no Transact dictionary table in schema {p.schema}")
    qualified = f"{_quote(p.schema)}.{_quote(table)}"
    return conn.execute(text(f"SELECT recid, xmlrecord FROM {qualified} {sql_tail}"), params)  # noqa: S608


def search_applications(conn: Connection, p: Probe, query: str = "", limit: int = 50) -> list[str]:
    pattern = "%" + query.strip().upper().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = _select_meta(
        conn,
        p,
        p.ss_table,
        "WHERE upper(recid) LIKE :q ORDER BY recid LIMIT :n",
        {"q": pattern, "n": max(1, min(limit, 500))},
    )
    return [r[0] for r in rows]


def read_ss(conn: Connection, p: Probe, applications: list[str]) -> dict[str, Any]:
    rows = _select_meta(conn, p, p.ss_table, "WHERE recid = ANY (:a)", {"a": applications})
    return {r[0]: r[1] for r in rows}


def _first(value: Any) -> str:
    while isinstance(value, list):
        value = value[0] if value else ""
    return str(value or "").strip()


def _pgm_field(fields: list[SsField], name: str) -> str | None:
    numbers = [f.number for f in fields if f.field_class == "SYS" and f.name.upper() == name and f.number]
    return str(numbers[0]) if numbers else None


def core_applications(conn: Connection, p: Probe, product: str = CORE_PRODUCT) -> list[str]:
    """Applications of the core product (EB) according to PGM.FILE: PRODUCT = EB and an application TYPE
    (H, U, L, T, W). Callers keep those with an SS record.

    The PRODUCT and TYPE field positions are read from STANDARD.SELECTION's own PGM.FILE record."""
    pgm_ss = read_ss(conn, p, ["PGM.FILE"]).get("PGM.FILE")
    if pgm_ss is None or p.pgm_table is None:
        raise AdapterError(
            "CORE_SET_UNAVAILABLE", "PGM.FILE is not available; choose applications explicitly"
        )
    fields = parse_ss_record(pgm_ss)
    product_no, type_no = _pgm_field(fields, "PRODUCT"), _pgm_field(fields, "TYPE")
    if product_no is None or type_no is None:
        raise AdapterError(
            "CORE_SET_UNAVAILABLE", "STANDARD.SELECTION of PGM.FILE has no PRODUCT or TYPE field"
        )
    wanted: list[str] = []
    for recid, raw in _select_meta(conn, p, p.pgm_table, "", {}):
        values = record_fields(raw)[2]
        if _first(values.get(product_no)) == product and _first(values.get(type_no)) in APPLICATION_TYPES:
            wanted.append(recid)
    return sorted(wanted)


def table_candidates(application: str, mnemonics: list[str]) -> list[str]:
    file_name = application.upper().replace(".", "_")
    return [f"F{m}_{file_name}" for m in mnemonics] + [f"F_{file_name}"]


def viewdef(conn: Connection, schema: str, view: str) -> str | None:
    return viewdefs(conn, schema, [view]).get(view)


def viewdefs(conn: Connection, schema: str, views: list[str]) -> dict[str, str]:
    if not views:
        return {}
    rows = conn.execute(
        text(
            "SELECT c.relname, pg_get_viewdef(c.oid, true) FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND c.relname = ANY (:v) AND c.relkind IN ('v', 'm')"
        ),
        {"s": schema, "v": views},
    )
    return {r[0]: str(r[1]) for r in rows}


def describe_applications(
    conn: Connection, p: Probe, ss_records: dict[str, Any], record_format: Storage = "XML"
) -> list[dict[str, Any]]:
    """Fields, tables, view and SS/view mismatches of several applications, with one catalogue query each for
    tables, views and view definitions (not one per application)."""
    candidates = {a: table_candidates(a, p.company_mnemonics) for a in ss_records}
    tables = _relations(conn, p.schema, [t for c in candidates.values() for t in c], "rp")
    ordered = {a: [tables[t] for t in c if t in tables] for a, c in candidates.items()}
    views = _relations(conn, p.schema, [f"V_{t}" for ts in ordered.values() for t in ts], "vm")
    view_of = {
        a: next((views[f"V_{t.upper()}"] for t in ts if f"V_{t.upper()}" in views), None)
        for a, ts in ordered.items()
    }
    definitions = viewdefs(conn, p.schema, [v for v in view_of.values() if v])
    out: list[dict[str, Any]] = []
    for application, record in ss_records.items():
        ss = parse_ss_record(record)
        view_name = view_of[application]
        columns = parse_viewdef(definitions.get(view_name or "") or "") if view_name else []
        out.append(
            {
                "application": application,
                "tables": ordered[application],
                "company_mnemonics": sorted(
                    {t[1:4].upper() for t in ordered[application] if not t.upper().startswith("F_")}
                ),
                "storage": record_format,
                "view": view_name,
                "view_columns": len(columns),
                "fields": [f.as_dict() for f in build_fields(application, ss, columns)],
                "mismatches": [asdict(m) for m in cross_check(ss, columns)] if columns else [],
            }
        )
    return out


def describe_application(
    conn: Connection, p: Probe, application: str, ss_record: Any, record_format: Storage = "XML"
) -> dict[str, Any]:
    """Fields, tables, view and SS/view mismatches of one application."""
    return describe_applications(conn, p, {application: ss_record}, record_format)[0]


def format_warnings(p: Probe, record_format: Storage) -> list[str]:
    """Report (never act on) a disagreement between the configured record format and the catalogue."""
    if p.catalogue_storage in {"JSON", "XML"} and p.catalogue_storage != record_format:
        return [
            f"configured record format {record_format} but the xmlrecord column looks like "
            f"{p.catalogue_storage}; check the source's record format"
        ]
    return []


def snapshot_from(
    conn: Connection,
    schema: str,
    applications: list[str] | None,
    record_format: Storage = "XML",
    core_limit: int = DEFAULT_CORE_LIMIT,
) -> dict[str, Any]:
    """Describe ``applications``; when None, the core set (EB applications from PGM.FILE), at most
    ``core_limit`` of them (alphabetically; the result says when it was cut)."""
    p = probe(conn, schema)
    core = applications is None
    wanted = core_applications(conn, p) if applications is None else applications
    records = read_ss(conn, p, wanted)
    present = [a for a in wanted if a in records]
    total = len(present)
    if core:
        present = present[:core_limit]
    apps = describe_applications(conn, p, {a: records[a] for a in present}, record_format)
    warnings = format_warnings(p, record_format)
    if core and total > len(present):
        warnings.append(
            f"core set cut to {len(present)} of {total} applications; raise the limit or capture more"
        )
    return {
        "adapter": "t24_tafj",
        "schema": schema,
        "storage": record_format,
        "catalogue_storage": p.catalogue_storage,
        "warnings": warnings,
        "core_set": core,
        "core_total": total if core else None,
        "core_truncated": core and total > len(present),
        "company_mnemonics": p.company_mnemonics,
        "applications": apps,
        # the core set lists every EB application; only explicitly requested applications are "not found"
        "not_found": [] if core else sorted(set(wanted) - set(records)),
    }


@contextmanager
def read_only(url: str) -> Iterator[Connection]:
    """A read-only session on the source database."""
    engine = create_engine(
        url,
        connect_args={"connect_timeout": 10, "options": "-c default_transaction_read_only=on"},
        pool_pre_ping=False,
    )
    try:
        with engine.connect() as conn:
            yield conn
    finally:
        engine.dispose()


def snapshot(
    url: str,
    schema: str,
    applications: list[str] | None,
    record_format: Storage = "XML",
    core_limit: int = DEFAULT_CORE_LIMIT,
) -> dict[str, Any]:
    with read_only(url) as conn:
        return snapshot_from(conn, schema, applications, record_format, core_limit)
