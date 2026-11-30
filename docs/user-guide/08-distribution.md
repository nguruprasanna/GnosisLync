# Distribution to client installations

Svarm publishes shared knowledge packages (for example Transact product knowledge) and clients receive them
in their own GnosisLync installation. There are two ways:

- **Signed bundles**: export a file on the Svarm instance, import it on the client instance.
- **Central API**: a client's service account fetches the latest published version from the Svarm instance.

Either way, the client reviews what arrives. Nothing is verified on import.

## What may leave an instance

Only content that may legally go to every client is distributed: Svarm-authored meaning, rules, mappings and
record formats, keyed by application and field name. Each client resolves positions from its own licensed
installation. Before every export, GnosisLync checks:

| Check | Refused when |
|---|---|
| Published | the version is not PUBLISHED |
| Shared | the package belongs to one organisation |
| Scope | the package is not Generic or Product |
| Sensitivity | an item is Confidential or Restricted |
| Licence | the evidence behind an item comes from a licence that is internal only, or does not allow cross-client reuse **for the client it came from** (that client's override, else the global licence) |
| Visibility | evidence of an organisation the exporting user cannot see (refused so it cannot slip through) |
| Merged entities | evidence on an entity that was merged into an item (directly or through a chain) counts for that item; a merged entity the exporting user cannot see is refused (`EVIDENCE_NOT_VISIBLE`), and so is a merge chain longer than 32 merges (`LINEAGE_TOO_DEEP`) |

If anything fails, the export is refused with `DISTRIBUTION_BLOCKED` and the list of reasons.

## Export and import a bundle

1. On the Svarm instance, **Packages**: open a shared package and click **Export** on a published version.
   You get a `gnosis.bundle/1` JSON file with the items, the package manifest and an Ed25519 signature.
   API: `GET /v1/packages/{id}/versions/{version}/export`.
2. On the client instance, **Packages → Import bundle** (administrators), or `POST /v1/package-imports` with
   the file as the body. GnosisLync checks that the publisher and its key are trusted, that the signature is
   valid and that the items match the manifest. If the file was changed, the import is refused. A file that
   is signed but malformed (missing or mistyped fields, items that are not valid knowledge) is refused with
   `BUNDLE_INVALID`; nothing is created.
3. The items become drafts (source **Package**) in the Inbox. Send them for review: a reviewer other than the
   importer approves them. Items identical to existing knowledge, or already waiting in the Inbox, are
   skipped. Each import is recorded (`GET /v1/package-imports`) and audited.

## Central mode

A client's service account (an API token from **Administration → Users**) calls
`GET /v1/packages/by-code/{code}/latest/export` on the Svarm instance and imports the response in the same
way. Package codes may contain `/`.

## Signing keys

Svarm creates, rotates and distributes the signing keys. Client installations never hold a signing key.

**Create the publisher key** (Svarm instance only):

```bash
scripts/gnosis-setup.sh --publisher       # new installation: writes GNOSIS_SIGNING_KEY into .env
python3 -c "import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())"   # by hand
```

`GNOSIS_SIGNING_KEY` is the base64 Ed25519 seed. Keep it secret, like the other values in `.env`.
`GNOSIS_PUBLISHER_NAME` is the name bundles are signed as (default `svarm`). The **Packages** page, or
`GET /v1/distribution/publisher`, shows the public key and its key id.

**Distribute the public key** to each client (never the signing key). The client's platform administrator
adds it in one of two ways:

- **In the web app** (recommended): **Packages → Trusted publishers → Add key**, or
  `POST /v1/distribution/trusted-publishers` with `{"publisher": "svarm", "public_key": "<base64>",
  "key_id": "<optional, checked>", "note": "…"}`. The key must be a valid Ed25519 public key; a given key id
  must match it. Takes effect at once, no restart. Audited as `publisher.trusted`.
- **In the environment** (a read-only starting list): set
  `GNOSIS_TRUSTED_PUBLISHERS='{"svarm": "<base64 public key>"}'` and restart. A publisher can have several
  keys: `{"svarm": ["<key 1>", "<key 2>"]}`.

The instance trusts the environment's list plus the web app's keys, minus every revoked key. Bundles are
matched to a key by key id.

**Confirm fingerprints out of band.** The Trusted publishers panel (and
`GET /v1/distribution/trusted-publishers`) shows each key's id and its fingerprint (the SHA-256 of the
public key in groups of four; the key id is its first 16 digits). Before relying on a key, read the
fingerprint to Svarm over a separate channel (for example by phone) and compare it with the one on the
Svarm instance's Packages page. Only platform administrators (shared write) can see or change this list.

**Revoke a key**: **Revoke** in the panel, or `POST /v1/distribution/trusted-publishers/{id}:revoke`
(audited as `publisher.revoked`). Revocation is **permanent**: the key can never be added again
(`KEY_REVOKED`), and it **overrides the environment**: bundles signed with it are refused
(`UNTRUSTED_PUBLISHER`) even if `GNOSIS_TRUSTED_PUBLISHERS` still lists it. To revoke a key that is only in
the environment, add it in the web app first, then revoke it (and remove it from the environment at the
next restart).

**Rotate a key** without interrupting clients:

1. Generate the new key on the Svarm side (a new seed gives a new key id). Do not use it yet.
2. Add the new public key on every client (web app, or next to the old one in the environment:
   `{"svarm": ["<new>", "<old>"]}`). Old and new are trusted together during the switch.
3. Switch the Svarm instance's `GNOSIS_SIGNING_KEY` to the new seed. New bundles are signed with the new
   key. Bundles signed with the old key are still accepted.
4. Once clients have no old bundles left to import, revoke the old key on each client (or remove it from
   their environment list). Bundles signed with it are then refused (`UNTRUSTED_PUBLISHER`).

If a key may have leaked, skip the waiting period: revoke the old key on the clients at once.
