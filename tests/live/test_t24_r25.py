"""Read-only check against a real Transact R25 PostgreSQL (opt-in; never in CI).

    GNOSIS_T24_LIVE_URL=postgresql://<read-only user>@<host>/<db> uv run pytest -m live tests/live

Uses a read-only session and reads only the dictionary tables and the catalogue. Nothing is written.
The R25 model bank stores records as JSON (the default from R25 on); the record format is still set
explicitly so the check does not depend on the environment's release.
"""

from __future__ import annotations

import os

import pytest

from gnosis.adapters import t24_tafj

URL = os.environ.get("GNOSIS_T24_LIVE_URL")
SCHEMA = os.environ.get("GNOSIS_T24_LIVE_SCHEMA", "public")

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not URL, reason="set GNOSIS_T24_LIVE_URL to run the live Transact check"),
]


def test_account_and_customer_are_discovered() -> None:
    assert URL
    snap = t24_tafj.snapshot(URL, SCHEMA, ["ACCOUNT", "CUSTOMER"], "JSON")
    apps = {a["application"]: a for a in snap["applications"]}
    assert set(apps) == {"ACCOUNT", "CUSTOMER"}
    assert snap["warnings"] == [], snap["warnings"]
    account = apps["ACCOUNT"]
    assert account["view"] and account["view"].upper() == "V_FBNK_ACCOUNT"
    assert account["view_columns"] == 509
    with t24_tafj.read_only(URL) as conn:
        columns = t24_tafj.parse_viewdef(t24_tafj.viewdef(conn, SCHEMA, account["view"]) or "")
    unmapped = [c.column for c in columns if c.field_no is None and c.function is None]
    print(
        f"ACCOUNT: {len(columns)} columns, {len(unmapped)} unclassified, {len(account['mismatches'])} mismatches"
    )
    assert len(columns) == 509
