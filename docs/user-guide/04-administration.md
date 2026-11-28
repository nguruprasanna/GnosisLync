# Administration

Administrators manage accounts, organisations and database sources (**Administration** in the menu).

## First steps after installation

1. Sign in as the initial administrator (created at installation, see [Installation](06-installation.md)).
   Change the password (click your name, top right).
2. **Administration → Organisations → New organisation**: create your bank (for example code `ACMEBANK`).
   You get access to it immediately.
3. In the organisation, add a **site** (`HQ`), a **system** (`T24-PRIMARY`, product Temenos Transact) and an
   **environment** (`PROD`, class Production, release R24). Knowledge about your installation is recorded per
   environment.
4. **Administration → Users → New user** for each colleague. Tick the organisations they may access and their
   roles.
5. Optional: **Database discovery → Connect a database**.

## Roles

| Role | Can review | Packages |
|---|---|---|
| Knowledge Reviewer | any domain, up to MEDIUM significance | – |
| Senior Knowledge Reviewer | any domain, up to HIGH (four-eyes) | – |
| Lending / AA Specialist | lending, interest & fees, up to HIGH | – |
| Banking GL Specialist | GL, accounting, recon, regulatory, up to HIGH | – |
| Data / Reporting Engineer | reporting & data mappings, up to MEDIUM | – |
| T24 Technical Developer | runtime & data, up to MEDIUM | – |
| Knowledge Steward | taxonomy only | builds, publishes, withdraws packages |

A user without a reviewer role can still add knowledge. Role profiles are YAML files in `roles/`; add or change
them there (they are versioned) and restart the service.

**Plan at least two reviewers.** Nobody can approve their own proposals, and HIGH significance items need two
different approvers.

## Permissions on an account

* **Organisations**: which banks' knowledge the user can see and change. Organisations are strictly isolated
  from one another by the database (row-level security).
* **Shared knowledge**: may propose generic banking and shared product knowledge.
* **Administrator**: accounts, organisations, database sources. Implies shared knowledge.
* **Service account**: for integrations. Cannot sign in to the Studio and can never review. Issue an **API
  token** (90 days) from the user's page. Copy it immediately; it is not shown again.
* **Revoke all tokens** signs the user out everywhere. Deactivating an account does the same.
  Changing a user's roles or organisations also revokes their tokens, so they sign in again with the new
  rights.

## Database sources

* Use a dedicated **read-only** database user.
* The connection string is encrypted with `GNOSIS_SECRET_KEY` and stored on the data volume. The database only
  keeps a `vault://local/…` reference, and the password is never displayed again.
* Only PostgreSQL is supported for discovery today.
* **Suspend** a source to block discovery runs; **Resume** to allow them again.

## Audit trail

Every proposal, submission, decision, upload, discovery run, account and organisation change writes an
append-only, hash-chained audit event. **Audit trail** shows the events for your organisations;
administrators also see platform events. Click an object reference to filter on it.

## Recovering access

If every administrator is locked out:

```bash
docker compose exec gnosis gnosis-entrypoint create-admin rescue "Rescue admin"
# or reset an existing password (also revokes that user's tokens):
docker compose exec -T gnosis python -m gnosis_api.cli reset-password admin <<< 'a-new-long-password'
```
