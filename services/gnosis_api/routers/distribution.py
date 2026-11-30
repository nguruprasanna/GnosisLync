"""Package distribution: signed bundle export, central export by code, import (gnosis.review.distribution)."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body, Path
from pydantic import BaseModel, ConfigDict, Field

from gnosis.config import Settings
from gnosis.context.db import tenant_transaction
from gnosis.review import distribution as service
from gnosis_api.deps import AdminCtx, Ctx, EngineDep, PlatformAdminCtx, SettingsDep
from gnosis_api.problems import ApiProblem

router = APIRouter(tags=["distribution"])

Semver = Annotated[str, Path(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=40)]


def _signer(settings: Settings) -> service.Signer:
    return service.Signer.from_seed(settings.publisher_name, settings.signing_seed())


def _trusted(settings: Settings) -> dict[str, list[str]]:
    try:
        return settings.trusted_publisher_keys()
    except ValueError as exc:
        raise ApiProblem(
            503, "TRUST_NOT_CONFIGURED", "Trusted publishers are misconfigured", str(exc)
        ) from exc


@router.get("/v1/packages/{package_id}/versions/{semver}/export")
def export_version(
    package_id: UUID, semver: Semver, ctx: AdminCtx, eng: EngineDep, settings: SettingsDep
) -> Any:
    """A signed ``gnosis.bundle/1`` of a published shared package version. Refused with DISTRIBUTION_BLOCKED
    when its content may not leave this instance (licence, sensitivity, scope, not published)."""
    signer = _signer(settings)
    with tenant_transaction(eng, ctx) as conn:
        return service.export_bundle(conn, ctx, package_id, semver, signer)


@router.get("/v1/packages/by-code/{code:path}/latest/export")
def export_latest(code: str, ctx: Ctx, eng: EngineDep, settings: SettingsDep) -> Any:
    """Central mode: the latest published version of a shared package, signed (for client service tokens)."""
    signer = _signer(settings)
    with tenant_transaction(eng, ctx) as conn:
        return service.export_latest(conn, ctx, code, signer)


@router.post("/v1/package-imports", status_code=201)
def import_bundle(
    bundle: Annotated[dict[str, Any], Body()], ctx: PlatformAdminCtx, eng: EngineDep, settings: SettingsDep
) -> dict[str, Any]:
    """Verify a bundle against the trusted publishers and turn its items into drafts for review."""
    trusted = _trusted(settings)
    with tenant_transaction(eng, ctx) as conn:
        return service.import_bundle(conn, ctx, bundle, trusted)


@router.get("/v1/package-imports")
def list_imports(ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"imports": service.list_imports(conn)}


@router.get("/v1/distribution/publisher")
def publisher(ctx: Ctx, eng: EngineDep, settings: SettingsDep) -> dict[str, Any]:
    """This instance's signing identity (public key only, never the seed) and the publishers it trusts.
    Shared writers see the effective trust (environment plus web app, minus revoked keys); other callers
    see the environment's starting list only (``web_managed`` false)."""
    seed = settings.signing_seed()
    signing = _signer(settings).describe() if seed else None
    trusted = _trusted(settings)
    web_managed = ctx.can_write_shared
    if web_managed:
        with tenant_transaction(eng, ctx) as conn:
            trusted = service.effective_trust(conn, ctx, trusted)
    return {
        "signing": signing,
        "web_managed": web_managed,
        "trusted": [
            {"publisher": name, "key_ids": ids}
            for name, ids in sorted(service.trusted_key_ids(trusted).items())
        ],
    }


class TrustedPublisherIn(BaseModel):
    """A publisher's public Ed25519 key (base64 of the 32 raw bytes). Never a private key or seed."""

    model_config = ConfigDict(extra="forbid")
    publisher: str = Field(min_length=1, max_length=100, pattern=r"^\S(.*\S)?$")
    public_key: str = Field(min_length=1, max_length=200)
    key_id: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=500)


@router.get("/v1/distribution/trusted-publishers")
def trusted_publishers(ctx: PlatformAdminCtx, eng: EngineDep, settings: SettingsDep) -> dict[str, Any]:
    """Every trusted publisher key: from the environment (``env``, read-only) and the web app (``web``),
    with key id, fingerprint (to confirm out of band) and revoked state."""
    trusted = _trusted(settings)
    with tenant_transaction(eng, ctx) as conn:
        return {"publishers": service.list_trusted(conn, ctx, trusted)}


@router.post("/v1/distribution/trusted-publishers", status_code=201)
def add_trusted_publisher(body: TrustedPublisherIn, ctx: PlatformAdminCtx, eng: EngineDep) -> dict[str, Any]:
    """Trust a publisher key. The key must be a valid Ed25519 public key; a given key id must match it; a
    revoked key can never be added again. Audited (``publisher.trusted``)."""
    with tenant_transaction(eng, ctx) as conn:
        return service.add_trusted(
            conn, ctx, body.publisher, body.public_key, expected_key_id=body.key_id, note=body.note
        )


@router.post("/v1/distribution/trusted-publishers/{publisher_id}:revoke")
def revoke_trusted_publisher(publisher_id: UUID, ctx: PlatformAdminCtx, eng: EngineDep) -> dict[str, Any]:
    """Revoke a web-trusted key for good; bundles signed with it are refused, also when the same key is in
    GNOSIS_TRUSTED_PUBLISHERS. Audited (``publisher.revoked``)."""
    with tenant_transaction(eng, ctx) as conn:
        return service.revoke_trusted(conn, ctx, publisher_id)
