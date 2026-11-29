"""Signed bundles: signing, verification, key rotation and tamper detection (no database)."""

from __future__ import annotations

import base64
import copy
import json
import secrets
from typing import Any

import pytest

from gnosis.config import Settings
from gnosis.review import distribution as dist
from gnosis.review.packages import PackageError, manifest_sha256

pytestmark = [pytest.mark.unit]


def seed() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode()


def bundle(signer: dist.Signer, scope: str = "PRODUCT") -> dict[str, Any]:
    members = [{"entity_id": "e1", "version_id": "v1", "kind": "faq", "canonical_key": "k", "version_no": 1}]
    manifest = {"format": "gnosis.package/1", "package": "p", "semver": "1.0.0", "members": members}
    return dist.sign(
        {
            "format": dist.BUNDLE_FORMAT,
            "publisher": signer.name,
            "key_id": signer.key_id,
            "package": {"code": "p", "scope": scope, "semver": "1.0.0"},
            "product_code": None,
            "manifest": manifest,
            "manifest_sha256": manifest_sha256(manifest).hex(),
            "items": [
                {
                    "entity_id": "e1",
                    "version_id": "v1",
                    "name": "Value date",
                    "confidence": 1.0,
                    "attributes": {"field_count": 5.0, "zero": 0.0, "ratio": 0.5},
                }
            ],
        },
        signer,
    )


def trusted(*signers: dist.Signer) -> dict[str, list[str]]:
    return {"svarm": [s.describe()["public_key"] for s in signers]}


def code(fn: Any, *args: Any) -> str:
    with pytest.raises(PackageError) as exc:
        fn(*args)
    return exc.value.code


def test_round_trip_and_canonical_json() -> None:
    signer = dist.Signer.from_seed("svarm", seed())
    b = bundle(signer)
    dist.verify_bundle(b, trusted(signer))
    assert dist.canonical_json({"b": 1, "a": "ä"}) == '{"a":"ä","b":1}'.encode()
    assert len(signer.key_id) == 16 and signer.describe()["publisher"] == "svarm"
    assert dist.trusted_key_ids(trusted(signer)) == {"svarm": [signer.key_id]}


def test_key_rotation_old_key_verifies_only_while_trusted() -> None:
    old, new = dist.Signer.from_seed("svarm", seed()), dist.Signer.from_seed("svarm", seed())
    signed_with_old = bundle(old)
    dist.verify_bundle(signed_with_old, trusted(new, old))  # both keys trusted during the rotation
    dist.verify_bundle(bundle(new), trusted(new, old))
    assert code(dist.verify_bundle, signed_with_old, trusted(new)) == "UNTRUSTED_PUBLISHER"


def test_tampering_and_untrusted_publishers_are_rejected() -> None:
    signer = dist.Signer.from_seed("svarm", seed())
    good = bundle(signer)
    t = trusted(signer)
    item = copy.deepcopy(good)
    item["items"][0]["name"] = "Changed"
    assert code(dist.verify_bundle, item, t) == "BAD_SIGNATURE"
    manifest = copy.deepcopy(good)
    manifest["manifest"]["package"] = "other"
    assert code(dist.verify_bundle, manifest, t) == "BAD_SIGNATURE"
    assert code(dist.verify_bundle, {**good, "signature": "not base64!"}, t) == "BAD_SIGNATURE"
    assert code(dist.verify_bundle, good, {"someone": t["svarm"]}) == "UNTRUSTED_PUBLISHER"
    assert code(dist.verify_bundle, good, {"svarm": ["%%%"]}) == "UNTRUSTED_PUBLISHER"
    assert code(dist.verify_bundle, ["x"], t) == "BUNDLE_INVALID"
    assert code(dist.verify_bundle, {k: v for k, v in good.items() if k != "items"}, t) == "BUNDLE_INVALID"


def js_style(value: Any) -> Any:
    """What JSON.stringify(JSON.parse(text)) does to numbers: integral floats lose their '.0'."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: js_style(v) for k, v in value.items()}
    if isinstance(value, list):
        return [js_style(v) for v in value]
    return value


def test_bundle_survives_javascript_reserialisation() -> None:
    signer = dist.Signer.from_seed("svarm", seed())
    b = bundle(signer)
    assert b["items"][0]["confidence"] == 1.0
    browser = json.loads(json.dumps(js_style(json.loads(json.dumps(b))), indent=2))
    item = browser["items"][0]
    assert type(item["confidence"]) is int and type(item["attributes"]["field_count"]) is int
    dist.verify_bundle(browser, trusted(signer))
    assert dist.canonical_json({"a": 1.0, "b": [0.0, 2.5]}) == b'{"a":1,"b":[0,2.5]}'


def test_signed_but_inconsistent_bundles_are_rejected() -> None:
    signer = dist.Signer.from_seed("svarm", seed())
    t = trusted(signer)
    wrong_hash = dist.sign({**bundle(signer), "manifest_sha256": "00"}, signer)
    assert code(dist.verify_bundle, wrong_hash, t) == "MANIFEST_MISMATCH"
    b = bundle(signer)
    extra = dist.sign({**b, "items": [*b["items"], {"entity_id": "e2", "version_id": "v2"}]}, signer)
    assert code(dist.verify_bundle, extra, t) == "MANIFEST_MISMATCH"
    assert code(dist.verify_bundle, bundle(signer, scope="SITE"), t) == "BUNDLE_INVALID"
    older = dist.sign({**b, "package": {**b["package"], "semver": "0.9.0"}}, signer)
    assert code(dist.verify_bundle, older, t) == "MANIFEST_MISMATCH"  # package and manifest must agree


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, "SIGNING_NOT_CONFIGURED"), ("", "SIGNING_NOT_CONFIGURED"), ("!!", "SIGNING_NOT_CONFIGURED"),
     (base64.b64encode(b"short").decode(), "SIGNING_NOT_CONFIGURED")],
)  # fmt: skip
def test_signing_key_must_be_a_32_byte_seed(value: str | None, expected: str) -> None:
    assert code(dist.Signer.from_seed, "svarm", value) == expected


def test_settings_parse_and_validate_trusted_publishers_and_signing_key() -> None:
    k1, k2 = (dist.Signer.from_seed("x", seed()).describe()["public_key"] for _ in range(2))
    assert Settings(trusted_publishers="").trusted_publisher_keys() == {}
    parsed = Settings(
        trusted_publishers=json.dumps({"svarm": k1, "other": [k1, k2]})
    ).trusted_publisher_keys()
    assert parsed == {"svarm": [k1], "other": [k1, k2]}
    short = base64.b64encode(b"short").decode()
    for bad in (
        "not json",
        '["x"]',
        '{"svarm": 1}',
        '{"svarm": [1]}',
        '{"svarm": "%%%"}',
        json.dumps({"svarm": short}),
    ):
        with pytest.raises(ValueError, match="GNOSIS_TRUSTED_PUBLISHERS"):
            Settings(trusted_publishers=bad).trusted_publisher_keys()
    assert Settings(signing_key="  ").signing_seed() is None  # type: ignore[arg-type]
    assert Settings(signing_key="abc").signing_seed() == "abc"  # type: ignore[arg-type]
    assert Settings().signing_seed() is None


def test_blocked_reasons_are_listed() -> None:
    blocked = dist.DistributionBlocked(
        [
            {"code": "NOT_PUBLISHED", "item": None, "detail": "x"},
            {"code": "SENSITIVITY", "item": "k", "detail": "y"},
        ]
    )
    assert blocked.code == "DISTRIBUTION_BLOCKED"
    assert "NOT_PUBLISHED: x" in str(blocked) and "SENSITIVITY (k): y" in str(blocked)
