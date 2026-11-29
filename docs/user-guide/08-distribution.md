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

If anything fails, the export is refused with `DISTRIBUTION_BLOCKED` and the list of reasons.

## Export and import a bundle

1. On the Svarm instance, **Packages**: open a shared package and click **Export** on a published version.
   You get a `gnosis.bundle/1` JSON file with the items, the package manifest and an Ed25519 signature.
   API: `GET /v1/packages/{id}/versions/{version}/export`.
2. On the client instance, **Packages → Import bundle** (administrators), or `POST /v1/package-imports` with
   the file as the body. GnosisLync checks that the publisher and its key are trusted, that the signature is
   valid and that the items match the manifest. If the file was changed, the import is refused.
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

**Distribute the public key** to each client (never the signing key). On the client, set:

```bash
GNOSIS_TRUSTED_PUBLISHERS='{"svarm": "<base64 public key>"}'
```

Then restart the client instance. A publisher can have several trusted keys: `{"svarm": ["<key 1>", "<key 2>"]}`. Bundles are matched to a key by key id.

**Rotate a key** without interrupting clients:

1. Generate the new key on the Svarm side. Do not use it yet.
2. Add the new public key to every client's trusted list, next to the old one:
   `{"svarm": ["<new>", "<old>"]}`.
3. Switch the Svarm instance's `GNOSIS_SIGNING_KEY` to the new seed. New bundles are signed with the new
   key. Bundles signed with the old key are still accepted.
4. Once clients have no old bundles left to import, remove the old key from their trusted lists. Bundles
   signed with it are then refused (`UNTRUSTED_PUBLISHER`).

If a key may have leaked, skip the waiting period: remove the old key from the clients at once.
