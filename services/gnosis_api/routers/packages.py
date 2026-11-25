"""Knowledge packages (docs/architecture/05 §2 Review: ``POST /v1/packages/{p}/versions``; 07 J3)."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, Path
from pydantic import BaseModel, ConfigDict, Field

from gnosis.context.db import tenant_transaction
from gnosis.review import packages as service
from gnosis_api.deps import AdminCtx, Ctx, EngineDep, RolesDep
from gnosis_api.problems import ApiProblem

router = APIRouter(prefix="/v1/packages", tags=["packages"])

RoleHeader = Annotated[str, Header(alias="X-Gnosis-Role", min_length=1, max_length=100)]
Semver = Annotated[str, Path(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=40)]


class WithdrawRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=2000)


@router.post("", status_code=201)
def create_package(
    body: service.PackageDefinition, ctx: AdminCtx, eng: EngineDep, roles: RolesDep, role: RoleHeader
) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        package_id = service.create_package(conn, ctx, body, role=role, roles=roles)
        return _package_or_404(conn, package_id)


@router.get("")
def list_packages(ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"packages": service.list_packages(conn)}


@router.get("/{package_id}")
def get_package(package_id: UUID, ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return _package_or_404(conn, package_id)


@router.post("/{package_id}/versions", status_code=201)
def build_version(
    package_id: UUID, ctx: AdminCtx, eng: EngineDep, roles: RolesDep, role: RoleHeader
) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        semver = service.build(conn, ctx, package_id, role=role, roles=roles)
        return _version_or_404(conn, package_id, semver)


@router.get("/{package_id}/versions/{semver}")
def get_version(package_id: UUID, semver: Semver, ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return _version_or_404(conn, package_id, semver)


@router.get("/{package_id}/versions/{semver}/manifest")
def get_manifest(package_id: UUID, semver: Semver, ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        found = service.get_manifest(conn, package_id, semver)
        if found is None:
            raise ApiProblem(404, "NOT_FOUND", "Package version not found")
        return found


@router.post("/{package_id}/versions/{semver}:publish")
def publish(
    *, package_id: UUID, semver: Semver, ctx: AdminCtx, eng: EngineDep, roles: RolesDep, role: RoleHeader
) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        service.publish(conn, ctx, package_id, semver, role=role, roles=roles)
        return _version_or_404(conn, package_id, semver)


@router.post("/{package_id}/versions/{semver}:withdraw")
def withdraw(
    *,
    package_id: UUID,
    semver: Semver,
    body: WithdrawRequest,
    ctx: AdminCtx,
    eng: EngineDep,
    roles: RolesDep,
    role: RoleHeader,
) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        now_serving = service.withdraw(
            conn, ctx, package_id, semver, reason=body.reason, role=role, roles=roles
        )
        return {"version": _version_or_404(conn, package_id, semver), "now_serving": now_serving}


def _package_or_404(conn: Any, package_id: UUID) -> dict[str, Any]:
    found = service.get_package(conn, package_id)
    if found is None:
        raise ApiProblem(404, "NOT_FOUND", "Package not found")
    return found


def _version_or_404(conn: Any, package_id: UUID, semver: str) -> dict[str, Any]:
    found = service.get_version(conn, package_id, semver)
    if found is None:
        raise ApiProblem(404, "NOT_FOUND", "Package version not found")
    return found
