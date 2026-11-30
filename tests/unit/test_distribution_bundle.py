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


# --------------------------------------------------------------------- malformed but validly signed (AC5)
def _drop(field_: str) -> Any:
    return lambda b: b.pop(field_)


def _set(path: tuple[Any, ...], value: Any) -> Any:
    def mutate(b: dict[str, Any]) -> None:
        target: Any = b
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value

    return mutate


MALFORMED: dict[str, Any] = {
    "publisher not a string": _set(("publisher",), 123),
    "no key_id": _drop("key_id"),
    "manifest not an object": _set(("manifest",), ["x"]),
    "manifest_sha256 not a string": _set(("manifest_sha256",), 7),
    "items not a list": _set(("items",), {"entity_id": "e1"}),
    "package not an object": _set(("package",), ["p"]),
    "package without code": lambda b: b["package"].pop("code"),
    "package semver not a version": _set(("package", "semver"), "one"),
    "package scope mistyped": _set(("package", "scope"), 5),
    "product_code mistyped": _set(("product_code",), 42),
    "manifest without members": lambda b: b["manifest"].pop("members"),
    "manifest members not a list": _set(("manifest", "members"), "e1"),
    "member not an object": _set(("manifest", "members", 0), "e1"),
    "member without entity_id": lambda b: b["manifest"]["members"][0].pop("entity_id"),
    "member version_id mistyped": _set(("manifest", "members", 0, "version_id"), 1),
    "item not an object": _set(("items", 0), "e1"),
    "item without version_id": lambda b: b["items"][0].pop("version_id"),
    "item entity_id mistyped": _set(("items", 0, "entity_id"), ["e1"]),
}


@pytest.mark.parametrize("mutate", MALFORMED.values(), ids=list(MALFORMED))
def test_signed_but_malformed_bundles_are_invalid_not_errors(mutate: Any) -> None:
    signer = dist.Signer.from_seed("svarm", seed())
    b = copy.deepcopy(bundle(signer))
    mutate(b)
    resigned = dist.sign(b, signer)
    assert code(dist.verify_bundle, resigned, trusted(signer)) == "BUNDLE_INVALID"


def test_unexpected_errors_during_verification_become_bundle_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    signer = dist.Signer.from_seed("svarm", seed())

    def broken(_: Any) -> bytes:
        raise TypeError("unhashable")

    monkeypatch.setattr(dist.packages, "manifest_sha256", broken)
    assert code(dist.verify_bundle, bundle(signer), trusted(signer)) == "BUNDLE_INVALID"


ITEM: dict[str, Any] = {
    "kind": "glossary_term", "scope": "PRODUCT", "canonical_key": "glossary:x", "name": "X", "definition": "d",
    "attributes": None, "domain_codes": [], "epistemic_class": "FACT", "financial_significance": "NONE",
    "confidence": 1.0, "sensitivity": "INTERNAL", "release_from": None, "release_to": None,
}  # fmt: skip


@pytest.mark.parametrize(
    "item",
    [
        {k: v for k, v in ITEM.items() if k != "name"},
        {**ITEM, "confidence": "high"},
        {**ITEM, "domain_codes": "abc"},
        {**ITEM, "attributes": [1]},
        "not an object",
        None,
    ],
    ids=[
        "no name",
        "confidence text",
        "domain codes text",
        "attributes list",
        "string",
        "null",
    ],
)
def test_invalid_item_content_is_bundle_invalid(item: Any) -> None:
    assert code(dist._item_content, item, None) == "BUNDLE_INVALID"


def test_valid_item_content_and_package_errors_pass_through(monkeypatch: pytest.MonkeyPatch) -> None:
    content = dist._item_content(ITEM, None)
    assert (content.status, content.shared, content.attributes) == ("CANDIDATE", True, {})

    def refuse(*_: Any) -> Any:
        raise PackageError("SOMETHING_ELSE", "kept as is")

    monkeypatch.setattr(dist, "_draft_content", refuse)
    assert code(dist._item_content, ITEM, None) == "SOMETHING_ELSE"


# --------------------------------------------------------------------- trusted publisher keys (AC2)
def test_ed25519_point_check_and_fingerprint() -> None:
    raw = base64.b64decode(dist.Signer.from_seed("svarm", seed()).describe()["public_key"])
    assert dist.is_ed25519_point(raw)
    assert not dist.is_ed25519_point(b"\xff" * 31 + b"\x7f")  # y >= p
    assert not dist.is_ed25519_point(b"\x00" * 31)  # wrong length
    assert dist.is_ed25519_point(b"\x01" + b"\x00" * 31)  # y = 1: the neutral point (x = 0) ...
    neutral = base64.b64encode(b"\x01" + b"\x00" * 31).decode()
    assert code(dist._public_key, neutral) == "KEY_INVALID"  # ... is never a trusted key (small order)
    assert not dist.is_ed25519_point(b"\x01" + b"\x00" * 30 + b"\x80")  # x = 0 with the sign bit set
    off_curve = next(
        bytes([i]) + b"\x00" * 31
        for i in range(2, 256)
        if not dist.is_ed25519_point(bytes([i]) + b"\x00" * 31)
    )
    assert len(off_curve) == 32
    fp = dist.fingerprint(raw)
    assert fp.replace(" ", "").startswith(dist.key_id(raw)) and len(fp.split()) == 16


# ---------------------------------------------------------------- small-order keys (CR m1, AC1)
# The eight points of small order (8·A is the identity), canonically encoded: libsodium's blocklist.
SMALL_ORDER = {
    "identity (order 1)": "01" + "00" * 31,
    "y = p-1 (order 2)": "ec" + "ff" * 30 + "7f",
    "y = 0 (order 4)": "00" * 32,
    "y = 0, sign (order 4)": "00" * 31 + "80",
    "order 8 a": "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
    "order 8 a, sign": "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc85",
    "order 8 b": "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
    "order 8 b, sign": "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa",
}
# Non-canonical encodings of small-order points: y >= p, or x = 0 with the sign bit set.
NON_CANONICAL = {
    "y = p": "ed" + "ff" * 30 + "7f",
    "y = p+1": "ee" + "ff" * 30 + "7f",
    "identity, sign": "01" + "00" * 30 + "80",
    "y = p-1, sign": "ec" + "ff" * 31,
}


def _b64hex(value: str) -> str:
    return base64.b64encode(bytes.fromhex(value)).decode()


@pytest.mark.parametrize("raw", SMALL_ORDER.values(), ids=list(SMALL_ORDER))
def test_small_order_keys_are_refused(raw: str) -> None:
    assert dist.is_ed25519_point(bytes.fromhex(raw)) and dist.is_small_order(bytes.fromhex(raw))
    with pytest.raises(PackageError, match="small order") as exc:
        dist._public_key(_b64hex(raw))
    assert exc.value.code == "KEY_INVALID"


def test_small_order_encodings_are_eight_distinct_points() -> None:
    assert len({bytes.fromhex(v) for v in SMALL_ORDER.values()}) == 8


@pytest.mark.parametrize("raw", NON_CANONICAL.values(), ids=list(NON_CANONICAL))
def test_non_canonical_small_order_encodings_are_refused(raw: str) -> None:
    assert not dist.is_ed25519_point(bytes.fromhex(raw))
    assert not dist.is_small_order(bytes.fromhex(raw))  # not a point at all
    assert code(dist._public_key, _b64hex(raw)) == "KEY_INVALID"


def test_valid_keys_are_accepted() -> None:
    for _ in range(16):
        public = dist.Signer.from_seed("svarm", seed()).describe()["public_key"]
        raw = dist._public_key(public)
        assert not dist.is_small_order(raw) and dist._public_key(f"  {public}\n") == raw


# ---------------------------------------------------------------- NUL characters (CR m3, AC3)
NUL_PLACES: dict[str, Any] = {
    "item string": _set(("items", 0, "name"), "Value\x00date"),
    "attribute value": _set(("items", 0, "attributes", "note"), "a\x00b"),
    "dict key": _set(("items", 0, "attributes", "k\x00"), 1),
    "list element": _set(("items", 0, "domain_codes"), ["ok", "x\x00"]),
    "publisher": _set(("publisher",), "svarm\x00"),
    "manifest member": _set(("manifest", "members", 0, "canonical_key"), "\x00"),
}


@pytest.mark.parametrize("mutate", NUL_PLACES.values(), ids=list(NUL_PLACES))
def test_signed_bundles_with_nul_are_invalid(mutate: Any) -> None:
    signer = dist.Signer.from_seed("svarm", seed())
    b = copy.deepcopy(bundle(signer))
    mutate(b)
    resigned = dist.sign(b, signer)
    with pytest.raises(PackageError, match="NUL") as exc:
        dist.verify_bundle(resigned, trusted(signer))
    assert exc.value.code == "BUNDLE_INVALID"


def test_item_content_refuses_nul_but_accepts_an_escaped_nul_text() -> None:
    assert code(dist._item_content, {**ITEM, "definition": "a\x00b"}, None) == "BUNDLE_INVALID"
    assert code(dist._item_content, {**ITEM, "attributes": {"x": ["\x00"]}}, None) == "BUNDLE_INVALID"
    content = dist._item_content({**ITEM, "definition": "literal \\u0000 text"}, None)
    assert content.definition == "literal \\u0000 text"
    signer = dist.Signer.from_seed("svarm", seed())
    b = copy.deepcopy(bundle(signer))
    b["items"][0]["name"] = "literal \\u0000"
    dist.verify_bundle(dist.sign(b, signer), trusted(signer))
