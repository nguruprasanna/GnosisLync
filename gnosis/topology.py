"""Organisations (tenants) and their site topology: sites → system instances → environments, plus the
shared catalogues (products, releases, knowledge kinds, domains, licences) the Studio needs.

Creating a tenant is a platform-administration act (shared-write). The creating administrator is granted the
new tenant immediately (their next token carries it); the rest of the topology is created inside the tenant.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text

from gnosis import audit
from gnosis.accounts.users import grant_tenant
from gnosis.context import RequestContext
from gnosis.knowledge.registry import KnowledgeError

CODE = r"^[A-Z0-9][A-Z0-9_-]{0,39}$"


class TopologyError(KnowledgeError):
    pass


class NewTenant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=CODE)
    name: str = Field(min_length=1, max_length=200)
    data_region: str = Field(default="EU", min_length=2, max_length=20)
    deployment_mode: Literal["SHARED", "DEDICATED"] = "SHARED"


class NewSite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=CODE)
    name: str = Field(min_length=1, max_length=200)


class NewInstance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site_id: UUID
    product_code: str = Field(min_length=1, max_length=60)
    code: str = Field(pattern=CODE)
    edition: str | None = Field(default=None, max_length=100)


class NewEnvironment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_id: UUID
    code: str = Field(pattern=CODE)
    env_class: Literal["PRODUCTION", "UAT", "TEST", "DEVELOPMENT", "DR"]
    release_code: str = Field(min_length=1, max_length=40)
    runtime: Literal["TAFC", "TAFJ", "OTHER"] | None = None
    db_platform: str | None = Field(default=None, max_length=60)


def _single_tenant(ctx: RequestContext) -> UUID:
    if len(ctx.tenant_ids) != 1:
        raise TopologyError("TENANT_REQUIRED", "select one organisation")
    return next(iter(ctx.tenant_ids))


def create_tenant(conn: Connection, ctx: RequestContext, t: NewTenant) -> UUID:
    if not ctx.can_write_shared or ctx.principal.user_id is None:
        raise TopologyError("ADMIN_REQUIRED", "only administrators can create organisations")
    exists = conn.execute(text("SELECT gnosis_tenant_code_taken(:c)"), {"c": t.code}).scalar()
    if exists:
        raise TopologyError("TENANT_EXISTS", f"organisation code {t.code!r} is already in use")
    tenant_id = uuid.uuid4()  # no RETURNING: the new row is not visible to this context yet
    conn.execute(
        text(
            "INSERT INTO tenant (tenant_id, code, name, deployment_mode, llm_policy_ref, data_region) "
            "VALUES (:id, :c, :n, :m, 'default', :r)"
        ),
        {"id": tenant_id, "c": t.code, "n": t.name, "m": t.deployment_mode, "r": t.data_region},
    )
    grant_tenant(conn, ctx.principal.user_id, tenant_id)
    audit.record(
        conn, ctx, "tenant.created", tenant_id=None, object_ref=f"tenant:{tenant_id}",
        details={"code": t.code, "name": t.name},
    )  # fmt: skip
    return tenant_id


def create_site(conn: Connection, ctx: RequestContext, s: NewSite) -> UUID:
    tenant_id = _single_tenant(ctx)
    site_id: UUID = conn.execute(
        text("INSERT INTO site (tenant_id, code, name) VALUES (:t, :c, :n) RETURNING site_id"),
        {"t": tenant_id, "c": s.code, "n": s.name},
    ).scalar_one()
    audit.record(conn, ctx, "site.created", tenant_id=tenant_id, object_ref=f"site:{site_id}")
    return site_id


def create_instance(conn: Connection, ctx: RequestContext, i: NewInstance) -> UUID:
    tenant_id = _single_tenant(ctx)
    product = conn.execute(
        text("SELECT product_id FROM product WHERE code = :c"), {"c": i.product_code}
    ).scalar()
    if product is None:
        raise TopologyError("NOT_FOUND", f"unknown product {i.product_code!r}")
    site = conn.execute(
        text("SELECT 1 FROM site WHERE site_id = :s AND tenant_id = :t"), {"s": i.site_id, "t": tenant_id}
    )
    if site.first() is None:
        raise TopologyError("NOT_FOUND", "site not found")
    instance_id: UUID = conn.execute(
        text(
            "INSERT INTO system_instance (tenant_id, site_id, product_id, code, edition) "
            "VALUES (:t, :s, :p, :c, :e) RETURNING instance_id"
        ),
        {"t": tenant_id, "s": i.site_id, "p": product, "c": i.code, "e": i.edition},
    ).scalar_one()
    audit.record(conn, ctx, "instance.created", tenant_id=tenant_id, object_ref=f"instance:{instance_id}")
    return instance_id


def create_environment(conn: Connection, ctx: RequestContext, e: NewEnvironment) -> UUID:
    tenant_id = _single_tenant(ctx)
    inst = conn.execute(
        text("SELECT product_id FROM system_instance WHERE instance_id = :i AND tenant_id = :t"),
        {"i": e.instance_id, "t": tenant_id},
    ).first()
    if inst is None:
        raise TopologyError("NOT_FOUND", "system instance not found")
    release = conn.execute(
        text("SELECT release_id FROM product_release WHERE product_id = :p AND code = :c"),
        {"p": inst.product_id, "c": e.release_code},
    ).scalar()
    if release is None:
        raise TopologyError("NOT_FOUND", f"unknown release {e.release_code!r} for this product")
    env_id: UUID = conn.execute(
        text(
            "INSERT INTO environment (tenant_id, instance_id, code, env_class, release_id, runtime, "
            "db_platform) VALUES (:t, :i, :c, :cls, :r, :rt, :db) RETURNING environment_id"
        ),
        {
            "t": tenant_id,
            "i": e.instance_id,
            "c": e.code,
            "cls": e.env_class,
            "r": release,
            "rt": e.runtime,
            "db": e.db_platform,
        },
    ).scalar_one()
    audit.record(conn, ctx, "environment.created", tenant_id=tenant_id, object_ref=f"environment:{env_id}")
    return env_id


def tree(conn: Connection) -> list[dict[str, Any]]:
    """Every visible tenant with its sites, instances and environments."""
    rows = conn.execute(
        text(
            """SELECT t.tenant_id, t.code, t.name, t.data_region,
                 coalesce((SELECT json_agg(json_build_object(
                     'site_id', s.site_id, 'code', s.code, 'name', s.name,
                     'instances', coalesce((SELECT json_agg(json_build_object(
                         'instance_id', i.instance_id, 'code', i.code, 'product_code', p.code,
                         'environments', coalesce((SELECT json_agg(json_build_object(
                             'environment_id', e.environment_id, 'code', e.code, 'env_class', e.env_class,
                             'release_code', r.code, 'runtime', e.runtime) ORDER BY e.code)
                           FROM environment e JOIN product_release r ON r.release_id = e.release_id
                           WHERE e.instance_id = i.instance_id AND e.valid_to IS NULL), '[]'::json))
                         ORDER BY i.code)
                       FROM system_instance i JOIN product p ON p.product_id = i.product_id
                       WHERE i.site_id = s.site_id), '[]'::json)) ORDER BY s.code)
                   FROM site s WHERE s.tenant_id = t.tenant_id), '[]'::json) AS sites
               FROM tenant t ORDER BY t.code"""
        )
    ).mappings()
    out = []
    for r in rows:
        d = dict(r)
        if isinstance(d["sites"], str):  # pragma: no cover - psycopg returns parsed json
            d["sites"] = json.loads(d["sites"])
        out.append(d)
    return out


def catalog(conn: Connection) -> dict[str, Any]:
    kinds = conn.execute(
        text(
            "SELECT kind, display_name, description, icon, allowed_scopes, attr_schema, sort_order "
            "FROM entity_kind ORDER BY sort_order, kind"
        )
    ).mappings()
    domains = conn.execute(
        text("SELECT code, name, description FROM knowledge_domain ORDER BY name")
    ).mappings()
    licences = conn.execute(
        text(
            "SELECT licence_id, name, owner, disclosure_policy, external_llm_allowed, cross_client_reuse "
            "FROM licence_policy ORDER BY name"
        )
    ).mappings()
    products = conn.execute(
        text(
            """SELECT p.product_id, p.code, p.vendor,
                      coalesce(json_agg(json_build_object('code', r.code, 'ordinal', r.ordinal)
                               ORDER BY r.ordinal) FILTER (WHERE r.release_id IS NOT NULL), '[]') AS releases
               FROM product p LEFT JOIN product_release r ON r.product_id = p.product_id
               GROUP BY p.product_id ORDER BY p.code"""
        )
    ).mappings()
    return {
        "kinds": [
            {**dict(k), "display_name": k["display_name"] or k["kind"].replace("_", " ").capitalize()}
            for k in kinds
        ],
        "domains": [dict(d) for d in domains],
        "licences": [dict(lic) for lic in licences],
        "products": [dict(p) for p in products],
    }
