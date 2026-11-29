"""Package distribution: signed bundle export, central export by code, import (gnosis.review.distribution)."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body, Path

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
def publisher(ctx: Ctx, settings: SettingsDep) -> dict[str, Any]:
    """This instance's signing identity (public key only) and the publishers it trusts."""
    seed = settings.signing_seed()
    signing = _signer(settings).describe() if seed else None
    trusted = _trusted(settings)
    return {
        "signing": signing,
        "trusted": [
            {"publisher": name, "key_ids": ids}
            for name, ids in sorted(service.trusted_key_ids(trusted).items())
        ],
    }
