# API access

Everything in the Studio uses the public REST API, so other systems can add and read knowledge the same way.
Interactive documentation: `/docs` on your GnosisLync server (OpenAPI at `/openapi.json`).

## Authentication

* **People** sign in: `POST /v1/auth/login` with `{"username", "password"}` returns `{"token"}`.
* **Integrations** use a service account. An administrator issues an API token for it
  (Administration → Users → the service account → *Issue API token*).

Send on every request:

| Header | Value |
|---|---|
| `Authorization` | `Bearer <token>` |
| `X-Gnosis-Purpose` | `KNOWLEDGE_ADMIN` to add or review; `REPORTING`, `TESTING` or `DISCOVERY` to read |
| `X-Gnosis-Tenant` | Organisation code. Required for organisation knowledge; omit for shared-only work |
| `X-Gnosis-Role` | Role you act under, for review decisions and package operations |

Errors are RFC 9457 problem documents with a stable `gnosis_code`, for example `REVIEW_AUTHORITY_INSUFFICIENT`.

## Main endpoints

| Purpose | Endpoint |
|---|---|
| Catalogue (kinds with widget fields, domains, licences, products) | `GET /v1/catalog` |
| Organisations, sites, systems, environments | `GET /v1/topology` |
| Add drafts (optionally `"send": true`) | `POST /v1/drafts` |
| List / edit / discard / send drafts | `GET /v1/drafts`, `PUT /v1/drafts/{id}`, `POST /v1/drafts:discard`, `POST /v1/drafts:send` |
| Upload a document (multipart) | `POST /v1/documents` |
| Chat capture | `POST /v1/chat` |
| Database sources and discovery runs | `GET/POST /v1/sources`, `POST /v1/sources/{id}:run` |
| Change sets and decisions | `GET /v1/change-sets`, `POST /v1/change-sets/{id}/decisions` |
| Knowledge base | `GET /v1/entities?q=&kind=&status=VERIFIED`, `GET /v1/entities/{id}` |
| Packages | `GET /v1/packages`, `GET /v1/packages/{id}/versions/{semver}/manifest` |
| Audit | `GET /v1/audit-events` |

## Example: add a glossary term and send it for review

```bash
curl -s -X POST https://gnosis.example.bank/v1/drafts \
  -H "Authorization: Bearer $TOKEN" -H 'X-Gnosis-Purpose: KNOWLEDGE_ADMIN' -H 'X-Gnosis-Tenant: ACMEBANK' \
  -H 'Content-Type: application/json' -d '{
  "source": "API", "send": true, "title": "Lending glossary import",
  "drafts": [{"content": {
     "kind": "glossary_term", "scope": "SITE", "environment_id": "<environment id>",
     "name": "Arrears", "definition": "Instalments past their due date and still unpaid.",
     "domain_codes": ["LENDING"], "financial_significance": "LOW"}}]}'
```

Draft content fields: `kind`, `scope` (`SITE`, `PRODUCT`, `GENERIC`), `environment_id` (SITE), `product_id`,
`shared` (shared PRODUCT knowledge), `name`, `definition`, `attributes` (the widget fields, e.g.
`{"formula": "…", "day_count": "ACT/360"}`), `domain_codes`, `financial_significance`
(`NONE`…`HIGH`), `epistemic_class`, `sensitivity`, optional `canonical_key` (stable identifier; derived from
kind and name when omitted).

## Example: upload a document

```bash
curl -s -X POST https://gnosis.example.bank/v1/documents \
  -H "Authorization: Bearer $TOKEN" -H 'X-Gnosis-Purpose: KNOWLEDGE_ADMIN' -H 'X-Gnosis-Tenant: ACMEBANK' \
  -F file=@lending-policy.pdf -F scope=SITE -F environment_id=<environment id> \
  -F licence_id=0c6b1a3e-1d2f-4c5b-9a8e-000000000001 -F classification=CONFIDENTIAL
```

Licence ids come from `GET /v1/catalog` (`licences`).

## Example: read approved knowledge

```bash
curl -s "https://gnosis.example.bank/v1/entities?status=VERIFIED&q=arrears" \
  -H "Authorization: Bearer $TOKEN" -H 'X-Gnosis-Purpose: REPORTING' -H 'X-Gnosis-Tenant: ACMEBANK'
```
