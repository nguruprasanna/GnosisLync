# GnosisLync

Svarm Banking Intelligence Platform: generic banking knowledge, pluggable core-banking product knowledge and
automatically discovered site knowledge, behind shared skills and APIs for RIS Sense, EKWORLD ekSense and
future Svarm products.

- **Design specification:** [`docs/README.md`](docs/README.md)
- **User guide:** [`docs/user-guide/`](docs/user-guide/01-getting-started.md) (also in the app under *User guide*)
- **Status:** Phase 1 in progress. Product-ready knowledge capture: web Studio, widgets, chat, documents,
  database discovery, human review, API, container deployment.

## Run it (containers)

```bash
scripts/gnosis-setup.sh            # once: writes .env with random secrets, prints the admin password
docker compose up -d --build       # postgres + migrations + API/Studio
open http://localhost:8080         # sign in as admin
```

Details, configuration, backups and upgrades: [Installation](docs/user-guide/06-installation.md).
Remote server: `scripts/gnosis-setup.sh --lan` (or `GNOSIS_BIND=0.0.0.0`) and a TLS reverse proxy, or an
SSH tunnel to port 8080.

## What you can do

| Capability | Where |
|---|---|
| **Studio web app** (`/app/`): sign-in, workspace (organisation + environment), home dashboard | `services/gnosis_api/static/app/` (no build step) |
| **Widgets**: one guided form per knowledge kind (glossary term, concept, rule, calculation, process, site rule, table, field, mapping, regulation, Q&A); fields come from the catalogue | `db/sql/0003_product.sql` (`entity_kind.attr_schema`), `js/knowledgeForm.js` |
| **Chat capture**: plain sentences become drafts; questions are answered from the knowledge base. Optional Claude assistance (`GNOSIS_LLM_PROVIDER=anthropic`) | `gnosis/capture/chat.py`, `gnosis/ingestion/llm.py` |
| **Documents**: PDF, Word, Markdown, text, CSV, HTML, JSON → candidates with the exact source passage as evidence; licence decides whether AI may process it | `gnosis/ingestion/` |
| **Database discovery**: register a PostgreSQL source (encrypted connection string), discover tables/columns/keys/comments read-only; re-runs propose only changes | `gnosis/discovery/sql.py`, `gnosis/storage/` |
| **Temenos Transact**: recognises a TAFJ database, reads its dictionary (STANDARD.SELECTION, PGM.FILE) metadata-only, proposes applications and fields with JSON/XML paths and view columns, flags dictionary/view mismatches, decodes pasted records; client-licensed metadata stays with the client | `gnosis/adapters/t24_tafj.py`, `gnosis/discovery/t24.py`, `gnosis/capture/transact.py` |
| **Distribution**: Ed25519-signed package bundles and a central export API, policy-checked (licence per client, sensitivity, scope); imports become drafts for review | `gnosis/review/distribution.py`, `gnosis/licences.py` |
| **Inbox**: every capture lands as a draft; edit, discard, send selections for review (existing items become UPDATE proposals; identical ones are skipped) | `gnosis/capture/drafts.py` |
| **Manual approval**: change sets reviewed by humans under role authority, no self-review, four-eyes for HIGH | `gnosis/review/` |
| **Accounts**: local users (scrypt), admin UI, service accounts with revocable API tokens, operator CLI | `gnosis/accounts/`, `services/gnosis_api/cli.py` |
| **Organisations**: tenants, sites, systems, environments created in the Studio | `gnosis/topology.py` |
| **API**: everything above over REST, OpenAPI at `/docs` | `services/gnosis_api/routers/` |

## Platform foundations (Phase 0 + Phase 1.1–1.2)

| Area | Where |
|---|---|
| Knowledge data model v1: topology, artefacts/evidence, entities/relations with versions, review, packages, consumer artefacts, discovery, audit | `db/sql/0001_core.sql`, `db/migrations/` |
| Tenant isolation: row-level security on every table; app role without `BYPASSRLS`; no context → zero rows | `db/migrations/versions/0001_core.py`, `gnosis/context/` |
| Lifecycle rules (candidates never auto-promote, four-eyes on HIGH significance), enforced in Python and backed by a DB trigger | `gnosis/knowledge/lifecycle.py` |
| Append-only, hash-chained audit log with verifier | `audit_event`, `gnosis_verify_audit_chain()` |
| Review workflow: change sets, human-only decisions under role authority (`roles/*.yaml`), no self-review, four-eyes for HIGH, no bulk approval of FINANCIAL items, base-version conflict checks, audit in the same transaction | `gnosis/review/`, `gnosis/knowledge/registry.py`, `gnosis/roles/` |
| Knowledge packages: immutable snapshots of VERIFIED knowledge per site/product/generic scope; automatic SemVer, human-only publish, withdraw with fallback, verifiable manifest hash | `gnosis/review/packages.py`, `db/sql/0002_packages.sql`, `/v1/packages` |
| Quality gates: ruff, mypy --strict, import-linter boundaries, gitleaks, pytest + coverage gates, pip-audit | `.pre-commit-config.yaml`, `.github/workflows/ci.yml` |

## Developer test drive (demo personas)

```bash
scripts/test-drive.sh          # add --reset to start from a clean database
```

Then open **http://127.0.0.1:58080/studio**. If you test-drove an earlier build, add `--reset` once so the demo
packages are seeded.

To open it from another machine:

- **Remote server (recommended):** keep the default and tunnel over SSH from your laptop:
  `ssh -L 58080:127.0.0.1:58080 <user>@<server>`, then open http://127.0.0.1:58080/studio locally.
- **Trusted LAN:** `scripts/test-drive.sh --lan` (or `GNOSIS_HOST=0.0.0.0`) listens on all interfaces and
  prints the URLs. Anyone who can reach the port can mint demo tokens, so never use it on a public IP
  without a firewall. Postgres stays bound to localhost either way. Change the port with `GNOSIS_PORT`.

The script starts the dev Postgres (port 55432), applies
migrations, loads two demo banks and runs the API in dev mode. Dev mode adds demo personas, a token
endpoint and the `/studio` console. It only starts against a localhost database and is off by default.

Use the **Acting as** menu to switch persona. A suggested 10-minute script:

1. **Asha (Bank A analyst)**, Explore: Bank A's fields, the AI-suggested rule and the shared concept.
   Bank B's data is absent.
2. Propose: keep the defaults (an AI-inferred HIGH, FINANCIAL lending rule), then **Create change set**,
   **Open it in Review** and **Submit for review**.
3. **Tomas (T24 technical)**, Review: approve, and see `REVIEW_AUTHORITY_INSUFFICIENT` (his authority
   stops at MEDIUM).
4. **RIS Sense (service)**: try to approve, and see `HUMAN_REVIEW_REQUIRED`.
5. **Lena (Lending)**: approve with a rationale. The item stays UNDER_REVIEW (1 of 2 approvals, four-eyes).
6. **Luis (Lending)**: approve. The item becomes VERIFIED, with basis `SPECIALIST_APPROVED`.
7. Explore as anyone in Bank A: open the rule, **Propose a change to this**, submit, and review it again.
   The old version becomes SUPERSEDED.
8. **Bea (Bank B)**: Bank A's knowledge and change sets are invisible.
9. **Sam (Svarm steward)**: pick "No tenant header" and propose a GENERIC concept with target SHARED.
10. **Sam**, tenant DEMO_A, **Packages** tab: open `DEMO_A/T24-PRIMARY/UAT`, **Build next version**.
    You get 0.1.0 with every VERIFIED Bank A item (and the rule from step 6, if you approved it). **Publish**,
    then **Verify manifest**. Build again: `NO_CHANGES`.
11. Change or approve more Bank A knowledge, then build again. The number follows the change: PATCH for a
    descriptive edit, MINOR for new items, MAJOR for a FINANCIAL change. If knowledge changes between build
    and publish, publishing is refused with `PACKAGE_STALE`.
12. **Asha** tries to build: `ROLE_NOT_GRANTED`. **Bea** sees only Bank B's package and the shared one.
    **Sam** with "No tenant header" builds and publishes the shared `banking-core` package.
13. **Sam**: withdraw a published version with a reason. Consumers fall back to the previous published version.
14. Audit tab: every proposal, submission, decision and package step. Refused attempts leave no event.

The "What the API said" panel shows each call with its status and error code.

## Local development

Requirements: [uv](https://docs.astral.sh/uv/), Docker.

```bash
uv sync                                   # Python 3.12 + dependencies
uv run pre-commit install && uv run pre-commit install --hook-type pre-push

# tests: unit tests need nothing; DB tests start pgvector/pgvector:pg16 via Testcontainers
uv run pytest -m unit
uv run pytest                              # everything
uv run pytest --cov --cov-report=json && uv run python scripts/check_coverage.py

# optional: run the API against a local database (see "Hands-on demo" below)
docker compose -f deploy/dev/docker-compose.yml up -d postgres
GNOSIS_MIGRATION_DATABASE_URL=postgresql+psycopg://gnosis_owner:dev-only-owner@localhost:55432/gnosis \
  uv run alembic upgrade head
GNOSIS_JWT_HS256_SECRET=$(openssl rand -hex 32) uv run uvicorn gnosis_api.main:app --reload
```

To run DB tests against an existing empty database instead of Testcontainers, set
`GNOSIS_TEST_DATABASE_URL` to a superuser/owner URL.

### Hands-on demo (Phase 0)

Dev stack ports are localhost-only and offset to avoid clashes: Postgres `55432`, MinIO `59000/59001`,
Vault `58200`. Demo data: two banks (`DEMO_A`, `DEMO_B`) each with their own meaning of the same T24
field, one AI-inferred HIGH-significance candidate rule in Bank A, and one shared verified concept.

```bash
docker compose -f deploy/dev/docker-compose.yml up -d postgres
GNOSIS_MIGRATION_DATABASE_URL=postgresql+psycopg://gnosis_owner:dev-only-owner@localhost:55432/gnosis \
  uv run alembic upgrade head
uv run python scripts/demo.py seed        # idempotent; prints tenant and entity ids
uv run python scripts/demo.py guards      # tries to break isolation/lifecycle/audit rules; all must be BLOCKED

# terminal 1
export GNOSIS_JWT_HS256_SECRET=$(openssl rand -hex 32)
uv run uvicorn gnosis_api.main:app --port 58080

# terminal 2 (export the same GNOSIS_JWT_HS256_SECRET)
A=$(uv run python scripts/demo.py token --tenant DEMO_A)
AB=$(uv run python scripts/demo.py token --tenant DEMO_A --tenant DEMO_B --sub user:consultant)
U=http://127.0.0.1:58080/v1/entities
H="X-Gnosis-Purpose: REPORTING"
curl -s -H "Authorization: Bearer $A" -H "$H" $U/3c1b6ff4-0a49-54f2-a57f-608e92b91e7c   # 200 own field
curl -s -H "Authorization: Bearer $A" -H "$H" $U/81cb12f9-f533-5c53-9941-530b981ee417   # 404 Bank B's field
curl -s -H "Authorization: Bearer $A" -H "$H" $U/15edbe4c-8595-5293-8dd1-d058fb8d7df8   # 200 shared concept
curl -s -H "Authorization: Bearer $A" -H "$H" -H "X-Gnosis-Tenant: DEMO_B" \
  $U/81cb12f9-f533-5c53-9941-530b981ee417                                               # 403 not entitled
curl -s -H "Authorization: Bearer $AB" -H "$H" -H "X-Gnosis-Tenant: DEMO_B" \
  $U/81cb12f9-f533-5c53-9941-530b981ee417                                               # 200 consultant
```

#### Try the review workflow (Phase 1)

```bash
H="X-Gnosis-Purpose: KNOWLEDGE_ADMIN"; T="X-Gnosis-Tenant: DEMO_A"
AUTHOR=$(uv run python scripts/demo.py token --tenant DEMO_A --sub user:author --human)
R1=$(uv run python scripts/demo.py token --tenant DEMO_A --sub user:rev1 --human --role lending_aa_specialist)
R2=$(uv run python scripts/demo.py token --tenant DEMO_A --sub user:rev2 --human --role lending_aa_specialist)
ENV=$(docker compose -f deploy/dev/docker-compose.yml exec -T postgres psql -U gnosis_owner -d gnosis -Atc \
  "SELECT environment_id FROM environment e JOIN tenant t USING (tenant_id) WHERE t.code='DEMO_A'")
CS=$(curl -s -X POST http://127.0.0.1:58080/v1/change-sets -H "Authorization: Bearer $AUTHOR" -H "$H" -H "$T" \
  -H 'Content-Type: application/json' -d '{"title":"Principal rule","target":"TENANT","items":[{"op":"CREATE",
  "scope":"SITE","kind":"business_rule","canonical_key":"site:rule:principal-balance-types","environment_id":"'$ENV'",
  "domain_codes":["LENDING"],"materiality":"FINANCIAL","version":{"name":"Principal balance types",
  "verification_basis":"AI_INFERRED","epistemic_class":"INTERPRETATION","financial_significance":"HIGH"}}]}')
ID=$(echo "$CS" | python3 -c 'import json,sys;print(json.load(sys.stdin)["change_set_id"])')
ITEM=$(echo "$CS" | python3 -c 'import json,sys;print(json.load(sys.stdin)["items"][0]["change_item_id"])')
curl -s -X POST http://127.0.0.1:58080/v1/change-sets/$ID:submit -H "Authorization: Bearer $AUTHOR" -H "$H" -H "$T"; echo
D='{"decisions":[{"change_item_id":"'$ITEM'","decision":"APPROVE","rationale":"matches AA conditions"}]}'
for R in "$AUTHOR" "$R1" "$R2"; do   # author refused (403), rev1 = 1 of 2 approvals, rev2 -> VERIFIED
  curl -s -X POST http://127.0.0.1:58080/v1/change-sets/$ID/decisions -H "Authorization: Bearer $R" -H "$H" -H "$T" \
    -H "X-Gnosis-Role: lending_aa_specialist" -H 'Content-Type: application/json' -d "$D"; echo; done
```

Interactive API docs: http://127.0.0.1:58080/docs. Reset everything:
`docker compose -f deploy/dev/docker-compose.yml down -v`.

### Database roles

| Role | Purpose |
|---|---|
| schema owner (`gnosis_owner` in dev) | runs migrations; owns all objects |
| `gnosis_app` (NOLOGIN) | privileges for the application: SELECT/INSERT/UPDATE, no DELETE, no BYPASSRLS |
| `gnosis_api` (LOGIN, member of `gnosis_app`) | what the API connects as |

Migrations are forward-only (expand/contract); `downgrade` is intentionally not implemented.

## Repository settings to apply on GitHub (not configurable from the repo)

Protect `main`:
- require a pull request with code-owner review (2 approvals for `db/`, lifecycle, context, auth, `.github/`),
- dismiss stale approvals; require linear history and signed commits; block force-pushes,
- required status checks: `static`, `secrets`, `tests`, `dependencies`.

Local hooks are a convenience; CI with branch protection is the enforced gate.
