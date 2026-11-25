"""Package SemVer, change classification, manifest and definition rules (no database)."""

import uuid

import pytest
from pydantic import ValidationError

from gnosis.review.packages import (
    Member,
    PackageDefinition,
    SemVer,
    build_manifest,
    diff_members,
    manifest_sha256,
    next_semver,
)
from gnosis.roles.profiles import PackageAuthority

pytestmark = pytest.mark.unit


def member(entity: uuid.UUID, version_no: int = 1, significance: str = "NONE") -> Member:
    return Member(entity, "site_field", f"key:{entity}", uuid.uuid4(), version_no, b"\x01" * 32, significance,
                  None, None)  # fmt: skip


def test_semver_parse_bump_and_order() -> None:
    v = SemVer.parse("1.2.3")
    assert str(v) == "1.2.3"
    assert (str(v.bump("MAJOR")), str(v.bump("MINOR")), str(v.bump("PATCH"))) == ("2.0.0", "1.3.0", "1.2.4")
    assert SemVer.parse("1.10.0") > SemVer.parse("1.9.9")
    for bad in ("1.2", "1.2.x", "v1.2.3", "1.2.3.4"):
        with pytest.raises(ValueError, match="not a semantic version"):
            SemVer.parse(bad)


def test_next_semver_never_reuses_numbers() -> None:
    assert str(next_semver(None, None, "MINOR")) == "0.1.0"
    assert str(next_semver(SemVer(1, 2, 0), SemVer(1, 2, 0), "PATCH")) == "1.2.1"
    assert str(next_semver(SemVer(1, 2, 0), SemVer(1, 3, 0), "MINOR")) == "1.4.0"  # 1.3.0 was a failed build
    assert str(next_semver(SemVer(1, 2, 0), SemVer(1, 3, 0), "PATCH")) == "1.3.1"  # monotonic
    assert str(next_semver(None, SemVer(1, 0, 0), "MINOR")) == "1.1.0"  # only a withdrawn 1.0.0 exists


def test_diff_levels() -> None:
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    old = {a: member(a), b: member(b)}
    assert diff_members(old, dict(old), {})["level"] is None
    assert diff_members(old, {**old, c: member(c)}, {})["level"] == "MINOR"
    removed = diff_members(old, {a: old[a]}, {})
    assert removed["level"] == "MAJOR"
    assert removed["removed"][0]["entity_id"] == str(b)
    edited = {a: member(a, 2), b: old[b]}
    assert diff_members(old, edited, {a: "DESCRIPTIVE"})["level"] == "PATCH"
    assert diff_members(old, edited, {a: "COSMETIC"})["level"] == "PATCH"
    assert diff_members(old, edited, {a: "SEMANTIC"})["level"] == "MINOR"
    financial = diff_members(old, edited, {a: "FINANCIAL"})
    assert financial["level"] == "MAJOR"
    assert financial["changed"][0] | {"materiality": None} == {
        **edited[a].ref(), "from_version_no": 1, "to_version_no": 2, "materiality": None,
    }  # fmt: skip
    # unknown materiality: conservative by financial significance
    assert diff_members(old, edited, {a: None})["level"] == "MINOR"
    significant = {a: member(a, 2, "HIGH"), b: old[b]}
    assert diff_members(old, significant, {a: None})["level"] == "MAJOR"


def test_manifest_is_canonical() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    pkg = {"code": "X", "scope": "SITE", "tenant_id": uuid.uuid4(), "environment_id": uuid.uuid4(),
           "product_id": None}  # fmt: skip
    members = {a: member(a), b: member(b)}
    m1 = build_manifest(pkg, "0.1.0", {"z": "1.0.0", "a": "2.0.0"}, members)
    m2 = build_manifest(pkg, "0.1.0", {"a": "2.0.0", "z": "1.0.0"}, dict(reversed(members.items())))
    assert manifest_sha256(m1) == manifest_sha256(m2)
    assert [m["entity_id"] for m in m1["members"]] == sorted([str(a), str(b)])
    assert m1["product_id"] is None
    assert manifest_sha256(build_manifest(pkg, "0.1.1", {}, members)) != manifest_sha256(m1)


@pytest.mark.parametrize(
    "body",
    [
        {"code": "x", "scope": "SITE", "target": "TENANT"},
        {"code": "x", "scope": "SITE", "target": "SHARED", "environment_id": str(uuid.uuid4())},
        {"code": "x", "scope": "GENERIC", "target": "TENANT"},
        {"code": "x", "scope": "GENERIC", "target": "SHARED", "product_id": str(uuid.uuid4())},
        {"code": "x", "scope": "PRODUCT", "target": "SHARED"},
        {"code": "x", "scope": "PRODUCT", "target": "SHARED", "product_id": str(uuid.uuid4()),
         "environment_id": str(uuid.uuid4())},
        {"code": "../etc", "scope": "GENERIC", "target": "SHARED"},
        {"code": "x", "scope": "GENERIC", "target": "SHARED", "extra": 1},
    ],
)  # fmt: skip
def test_invalid_definitions(body: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        PackageDefinition.model_validate(body)


def test_valid_definitions() -> None:
    PackageDefinition.model_validate({"code": "banking-core", "scope": "GENERIC", "target": "SHARED"})
    PackageDefinition.model_validate(
        {
            "code": "NLB/T24-PRIMARY/UAT",
            "scope": "SITE",
            "target": "TENANT",
            "environment_id": str(uuid.uuid4()),
        }
    )
    PackageDefinition.model_validate(
        {"code": "temenos-transact", "scope": "PRODUCT", "target": "TENANT", "product_id": str(uuid.uuid4())}
    )


def test_package_authority_rejects_unknown_scopes() -> None:
    assert PackageAuthority(scopes=frozenset({"SITE"})).scopes == {"SITE"}
    with pytest.raises(ValidationError, match="unknown package scopes"):
        PackageAuthority(scopes=frozenset({"EVERYTHING"}))


def test_only_the_steward_profile_manages_packages() -> None:
    from pathlib import Path

    from gnosis.roles import RoleRegistry

    reg = RoleRegistry.load(Path(__file__).resolve().parents[2] / "roles")
    holders = {r for r in reg.ids() if (p := reg.get(r)) is not None and p.package_authority.scopes}
    assert holders == {"knowledge_steward"}
