# Installation (containers)

GnosisLync runs as a small Docker Compose stack:

| Container | What it does |
|---|---|
| `postgres` | PostgreSQL 16 with pgvector. Holds the knowledge base. Not published to the host. |
| `migrate` | Applies database migrations, then exits. |
| `gnosis` | The API and the Studio web app on port 8080. Uploaded documents, snapshots and encrypted source secrets live on the `gnosis-data` volume. |

## Requirements

Docker Engine 24+ with Compose v2, 2 CPU, 4 GB RAM, and disk for the documents you upload.

## Install

```bash
git clone <repository> gnosislync && cd gnosislync
scripts/gnosis-setup.sh          # writes .env with random secrets and prints the admin password
docker compose up -d --build
docker compose ps                # gnosis should be "healthy"
```

Open **http://localhost:8080** and sign in as `admin` with the printed password.

To reach it from other machines, either run `scripts/gnosis-setup.sh --lan` (binds to all interfaces) or set
`GNOSIS_BIND=0.0.0.0` in `.env`, and put a TLS-terminating reverse proxy (nginx, Traefik, Caddy) in front.
Never expose it over plain HTTP outside a trusted network. Behind a proxy, set `GNOSIS_FORWARDED_ALLOW_IPS` to
the proxy's address.

## Configuration (.env)

| Variable | Meaning |
|---|---|
| `GNOSIS_OWNER_DB_PASSWORD` | Schema owner password (migrations only) |
| `GNOSIS_API_DB_PASSWORD` | Application database role (no row-level-security bypass) |
| `GNOSIS_JWT_SECRET` | Signs sign-in and API tokens (32+ characters). Changing it signs everyone out |
| `GNOSIS_SECRET_KEY` | Encrypts database-source connection strings. Keep it safe; without it, stored sources cannot be used |
| `GNOSIS_ADMIN_USERNAME` / `GNOSIS_ADMIN_PASSWORD` | Initial administrator, created only while no accounts exist |
| `GNOSIS_BIND`, `GNOSIS_PORT` | Host address and port of the Studio/API |
| `GNOSIS_SAMPLE_BANK` | `true` creates a sample core-banking database for trying discovery |
| `GNOSIS_LLM_PROVIDER` | `none` (default, rule-based) or `anthropic` (AI-assisted chat and document extraction) |
| `GNOSIS_LLM_MODEL`, `ANTHROPIC_API_KEY` | Model and key for `anthropic` |
| `GNOSIS_TOKEN_TTL_HOURS` | Sign-in session length (default 12) |
| `GNOSIS_MAX_UPLOAD_MB` | Largest document accepted (default 25) |

After editing `.env`: `docker compose up -d`.

### AI assistance

With `GNOSIS_LLM_PROVIDER=anthropic` and an `ANTHROPIC_API_KEY`, the chat becomes conversational and document
extraction uses Claude. Documents are only sent to the AI service when their licence allows external AI
processing; otherwise the built-in rule-based extractor is used. AI output is always marked *AI inferred*
and reviewed by people. Check your bank's policy before enabling it.

## Try database discovery with the sample bank

The sample database (`GNOSIS_SAMPLE_BANK=true`) contains customers, accounts, loans, schedules and GL postings
with documented columns. In **Database discovery**, connect it with:

```
postgresql://sample_reader:sample-reader@postgres:5432/sample_bank
```

## Operations

```bash
docker compose logs -f gnosis                      # application log
docker compose pull && docker compose up -d --build   # upgrade; migrations run automatically
docker compose exec postgres pg_dump -U gnosis_owner gnosis > gnosis-$(date +%F).sql   # backup the database
docker run --rm -v gnosislync_gnosis-data:/data -v "$PWD":/b alpine tar czf /b/gnosis-data.tgz /data   # backup files
```

Back up **both** the database and the `gnosis-data` volume, and keep `.env` (especially `GNOSIS_SECRET_KEY`)
somewhere safe. `docker compose down` keeps your data; `docker compose down -v` deletes it.

Health check: `GET /healthz`.
