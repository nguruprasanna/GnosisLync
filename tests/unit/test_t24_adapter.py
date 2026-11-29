"""TAFJ adapter: view parsing, SS parsing, SS/view cross-check, record paths and the record decoder.

The fixtures copy the *shapes* observed on a Transact R25 PostgreSQL installation (field numbers, JSON
layout, pg_get_viewdef syntax) with made-up names and values; no client data.
"""

from __future__ import annotations

import json

import pytest

from gnosis.adapters import t24_tafj as t24

pytestmark = [pytest.mark.unit]

# pg_get_viewdef(oid, true) output: alias prefixes, ::text casts and extra parentheses.
VIEWDEF = """ SELECT a.recid AS "RECID",
    a.xmlrecord ->> '1'::text AS "CUSTOMER",
    a.xmlrecord ->> '2'::text AS "CATEGORY",
    (a.xmlrecord -> '3'::text) ->> 0 AS "ACCOUNT_TITLE_1",
    a.xmlrecord -> '3'::text AS "ACCOUNT_TITLE_1_3",
    ((a.xmlrecord -> '20'::text) -> 0) ->> 0 AS "LOCAL_REF_1",
    ((a.xmlrecord -> '20'::text) -> 1) ->> 0 AS "LOCAL_REF_2",
    tafjfn_account_balance(a.recid, a.xmlrecord, 'X,Y'::character varying) AS "WORKING_BALANCE",
    tafj_join(a.xmlrecord ->> '1'::text, 'CUSTOMER'::text, '7'::text) AS "CUSTOMER_SECTOR",
    "substring"(a.recid::text, 9, 4) AS "ID_SUFFIX"
   FROM fbnk_account a;"""

SS_ACCOUNT = {
    "1": [
        "@ID",
        "CUSTOMER",
        "CATEGORY",
        "ACCOUNT.TITLE.1",
        "LOCAL.REF",
        "WORKING.BALANCE",
        "CUSTOMER.SECTOR",
    ],
    "2": ["D", "D", "D", "D", "D", "I", "J"],
    "3": ["0", "1", "2", "3", "20", "SUBR('ACC.BAL')", "CUSTOMER>CUSTOMER>SECTOR"],
    "5": ["", "", "", "", "", "MD2", ""],
    "6": ["20L", "10R", "4R", "35L", "35L", "19R", "4R"],
    "10": ["S", "S", "S", "M", "M", "S", "S"],
    "14": ["", "CUSTOMER", "CATEGORY", "", "", "", ""],
    "15": ["SEGMENT.CODE", "RISK.CLASS", "ID.SUFFIX"],
    "16": ["D", "D", "I"],
    "17": ["LOCAL.REF<1,1>", "LOCAL.REF<1,2>", "@ID[9,4]"],
    "24": ["S", "S", "S"],
    "col_counter": 27,
}


def fields() -> list[t24.T24Field]:
    return t24.build_fields("ACCOUNT", t24.parse_ss_record(SS_ACCOUNT), t24.parse_viewdef(VIEWDEF))


def test_view_parser_maps_account_shapes() -> None:
    cols = {c.column: c for c in t24.parse_viewdef(VIEWDEF)}
    assert cols["RECID"].field_no == 0
    assert (cols["CUSTOMER"].field_no, cols["CUSTOMER"].mv, cols["CUSTOMER"].whole) == (1, None, False)
    assert cols["CATEGORY"].field_no == 2
    assert (cols["ACCOUNT_TITLE_1"].field_no, cols["ACCOUNT_TITLE_1"].mv) == (3, 1)
    assert cols["ACCOUNT_TITLE_1_3"].whole and cols["ACCOUNT_TITLE_1_3"].field_no == 3
    assert (cols["LOCAL_REF_1"].field_no, cols["LOCAL_REF_1"].sv, cols["LOCAL_REF_1"].mv) == (20, 1, 1)
    assert cols["LOCAL_REF_2"].sv == 2
    assert cols["WORKING_BALANCE"].function == "tafjfn_account_balance"
    assert cols["CUSTOMER_SECTOR"].function == "tafj_join" and cols["CUSTOMER_SECTOR"].field_no is None
    other = cols["ID_SUFFIX"]
    assert other.field_no is None and other.function is None and "substring" in other.expression
    assert len(cols) == 10


def test_view_parser_tolerates_unqualified_and_plain_syntax() -> None:
    cols = t24.parse_viewdef(
        "SELECT xmlrecord->>'5' AS mnemonic, (xmlrecord->'7')->>2 AS \"X\", (xmlrecord->'20')->3 AS lr FROM t"
    )
    assert [(c.column, c.field_no, c.mv, c.sv, c.whole) for c in cols] == [
        ("mnemonic", 5, None, None, False),
        ("X", 7, 3, None, False),
        ("lr", 20, None, 4, True),
    ]
    with pytest.raises(t24.AdapterError) as exc:
        t24.parse_viewdef("WITH x AS (SELECT 1) SELECT * FROM x")
    assert exc.value.code == "VIEW_UNSUPPORTED"


def test_ss_parser_reads_sys_and_usr_fields() -> None:
    ss = {f.name: f for f in t24.parse_ss_record(SS_ACCOUNT)}
    assert ss["CUSTOMER"].number == 1 and ss["CUSTOMER"].related_file == "CUSTOMER"
    assert ss["ACCOUNT.TITLE.1"].single_multi == "M"
    assert ss["WORKING.BALANCE"].sys_type == "I" and ss["WORKING.BALANCE"].conversion == "MD2"
    assert ss["CUSTOMER.SECTOR"].field_no == "CUSTOMER>CUSTOMER>SECTOR"
    assert ss["SEGMENT.CODE"].field_class == "USR" and ss["SEGMENT.CODE"].local_ref_position == 1
    assert ss["RISK.CLASS"].local_ref_position == 2
    assert ss["ID.SUFFIX"].field_no == "@ID[9,4]" and ss["ID.SUFFIX"].number is None
    # the same SS record stored as XML gives the same definitions [VERIFY-T24]
    xml = (
        '<row id="ACCOUNT"><c1>CUSTOMER</c1><c1 m="2">CATEGORY</c1><c2>D</c2><c2 m="2">D</c2>'
        '<c3>1</c3><c3 m="2">2</c3><c10>S</c10><c10 m="2">S</c10></row>'
    )
    assert [f.name for f in t24.parse_ss_record(xml)] == ["CUSTOMER", "CATEGORY"]


def test_fields_get_json_paths_view_columns_and_multiplicity() -> None:
    by = {f.name: f for f in fields()}
    assert (by["CUSTOMER"].json_path, by["CUSTOMER"].multiplicity, by["CUSTOMER"].view_column) == (
        '$."1"',
        "SINGLE",
        "CUSTOMER",
    )
    assert by["CATEGORY"].json_path == '$."2"'
    assert (by["ACCOUNT.TITLE.1"].json_path, by["ACCOUNT.TITLE.1"].view_column) == (
        '$."3"[*]',
        "ACCOUNT_TITLE_1",
    )
    assert by["ACCOUNT.TITLE.1"].multiplicity == "MULTI"
    seg = by["SEGMENT.CODE"]
    assert (seg.multiplicity, seg.json_path, seg.view_column, seg.local_ref_position) == (
        "SUB",
        '$."20"[0][*]',
        "LOCAL_REF_1",
        1,
    )
    assert seg.xml_path == '/row/c20[@s="1"]'
    assert by["RISK.CLASS"].json_path == '$."20"[1][*]'
    assert by["LOCAL.REF"].json_path == '$."20"[*][*]' and by["LOCAL.REF"].multiplicity == "SUB"
    wb = by["WORKING.BALANCE"]
    assert (wb.json_path, wb.view_column, wb.expression) == (None, "WORKING_BALANCE", "SUBR('ACC.BAL')")
    sector = by["CUSTOMER.SECTOR"]
    assert sector.view_column == "CUSTOMER_SECTOR" and sector.expression == "CUSTOMER>CUSTOMER>SECTOR"
    assert by["ID.SUFFIX"].expression == "@ID[9,4]" and by["ID.SUFFIX"].view_column == "ID_SUFFIX"
    assert by["@ID"].view_column == "RECID" and by["@ID"].json_path is None
    assert t24.xml_path(3, "MULTI") == "/row/c3"


def test_cross_check_is_clean_for_matching_ss_and_view() -> None:
    assert t24.cross_check(t24.parse_ss_record(SS_ACCOUNT), t24.parse_viewdef(VIEWDEF)) == []


@pytest.mark.parametrize(
    ("change", "kind", "field"),
    [
        (lambda ss, v: (ss, v.replace('a.xmlrecord ->> \'2\'::text AS "CATEGORY",', "")), "MISSING_IN_VIEW", "CATEGORY"),
        (lambda ss, v: (ss, v.replace("AS \"RECID\",", "AS \"RECID\", a.xmlrecord ->> '9'::text AS \"EXTRA\",")),
         "MISSING_IN_SS", "EXTRA"),
        (lambda ss, v: ({**ss, "10": ["S", "S", "M", "M", "M", "S", "S"]}, v), "MULTIPLICITY", "CATEGORY"),
        (lambda ss, v: ({**ss, "10": ["S", "S", "S", "S", "M", "S", "S"]}, v), "MULTIPLICITY", "ACCOUNT.TITLE.1"),
        (lambda ss, v: (ss, v.replace('AS "CATEGORY"', 'AS "PRODUCT_LINE"')), "NAME", "CATEGORY"),
        (lambda ss, v: (ss, v.replace("((a.xmlrecord -> '20'::text) -> 1) ->> 0 AS \"LOCAL_REF_2\",", "")),
         "MISSING_IN_VIEW", "RISK.CLASS"),
        (lambda ss, v: ({**ss, "15": ["SEGMENT.CODE"], "16": ["D"], "17": ["LOCAL.REF<1,1>"]}, v),
         "MISSING_IN_SS", "LOCAL_REF_2"),
        (lambda ss, v: (ss, v.replace('AS "WORKING_BALANCE"', 'AS "WB"')), "MISSING_IN_VIEW", "WORKING.BALANCE"),
    ],
)  # fmt: skip
def test_cross_check_flags_every_mismatch(change, kind: str, field: str) -> None:  # type: ignore[no-untyped-def]
    ss, view = change(SS_ACCOUNT, VIEWDEF)
    found = t24.cross_check(t24.parse_ss_record(ss), t24.parse_viewdef(view))
    assert (kind, field) in {(m.kind, m.field) for m in found}, found


def test_decode_json_record_names_values_and_local_refs() -> None:
    record = {
        "1": "100001",
        "2": "1001",
        "3": ["Main account", "Second line"],
        "20": [["A1"], ["LOW"]],
        "col_counter": 20,
    }
    out = t24.decode_record(json.dumps(record), fields())
    by = {f["name"]: f["value"] for f in out["fields"]}
    assert out["format"] == "JSON" and out["other_keys"] == ["col_counter"]
    assert by["CUSTOMER"] == "100001" and by["ACCOUNT.TITLE.1"] == ["Main account", "Second line"]
    assert by["SEGMENT.CODE"] == ["A1"] and by["RISK.CLASS"] == ["LOW"]
    unknown = t24.decode_record({"99": "x"}, fields())
    assert unknown["fields"] == [{"field_no": 99, "name": None, "value": "x"}]


def test_decode_xml_record() -> None:
    xml = (
        '<row id="12345"><c1>100001</c1><c3>Main</c3><c3 m="2">Second</c3>'
        '<c20>A1</c20><c20 s="2">LOW</c20><junk>x</junk></row>'
    )
    out = t24.decode_record(xml, fields())
    by = {f["name"]: f["value"] for f in out["fields"]}
    assert out["format"] == "XML" and out["id"] == "12345"
    assert by["CUSTOMER"] == "100001" and by["ACCOUNT.TITLE.1"] == ["Main", "Second"]
    assert by["LOCAL.REF"] == [["A1", "LOW"]]


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ('<!DOCTYPE x [<!ENTITY a "b">]><row/>', "RECORD_REFUSED"),
        ('<row><c1 m="x">1</c1></row>', "RECORD_INVALID"),
        ('<row><c1 s="0">1</c1></row>', "RECORD_INVALID"),
        ('<row><c1 m="9999999">1</c1></row>', "RECORD_INVALID"),
        ('{"1": ' + "[" * 100_000 + "]" * 100_000 + "}", "RECORD_INVALID"),
        ("<row><c1>", "RECORD_INVALID"),
        ("{not json", "RECORD_INVALID"),
        ("[1, 2]", "RECORD_INVALID"),
        ("hello", "RECORD_INVALID"),
        (42, "RECORD_INVALID"),
        ("{" + " " * t24.MAX_RECORD_BYTES + "}", "RECORD_TOO_LARGE"),
    ],
)
def test_decoder_refuses_unsafe_or_invalid_input(raw: object, code: str) -> None:
    with pytest.raises(t24.AdapterError) as exc:
        t24.decode_record(raw, [])
    assert exc.value.code == code


def test_table_candidates_and_guard() -> None:
    assert t24.table_candidates("AA.ARRANGEMENT", ["BNK", "DE1"]) == [
        "FBNK_AA_ARRANGEMENT",
        "FDE1_AA_ARRANGEMENT",
        "F_AA_ARRANGEMENT",
    ]
    not_t24 = t24.Probe("public", False, None, "UNKNOWN")
    with pytest.raises(t24.AdapterError) as exc:
        t24.search_applications(None, not_t24)  # type: ignore[arg-type]
    assert exc.value.code == "NOT_T24_SOURCE"
    wrong = t24.Probe("public", True, "FBNK_ACCOUNT", "JSON")
    with pytest.raises(t24.AdapterError):
        t24.read_ss(None, wrong, ["ACCOUNT"])  # type: ignore[arg-type]
