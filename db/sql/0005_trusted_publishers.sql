-- GnosisLync migration 0005 — trusted publishers managed in the web app; licence lineage across merges.
--
-- * trusted_publisher: public Ed25519 keys of package publishers this instance accepts, added by platform
--   administrators in the web app. They add to the read-only starting list in GNOSIS_TRUSTED_PUBLISHERS.
--   Rows are never deleted, only revoked; a revoked key id is refused even if it is also listed in the
--   environment. Only the public key is stored: the private signing key (GNOSIS_SIGNING_KEY) never reaches
--   the database. key_id is the export side's fingerprint scheme: the first 16 hex characters of the
--   SHA-256 of the raw public key.
-- * gnosis_merged_into: every entity merged (directly or through a chain) into one of the given entities,
--   attributed to that entity, so the distribution policy also checks evidence on merged-away entities.
-- * Note: from this release on, Transact sources without a record_format default to JSON from release R25
--   (gnosis.discovery.t24.JSON_FROM_RELEASE); the R26 release row seeded by 0004 is unchanged.
-- Executed by the schema owner, verbatim (no placeholders).

CREATE TABLE trusted_publisher (
  publisher_id  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  publisher     text NOT NULL CHECK (length(publisher) BETWEEN 1 AND 100),
  key_id        text NOT NULL,
  public_key    bytea NOT NULL CHECK (length(public_key) = 32),
  note          text CHECK (note IS NULL OR length(note) <= 500),
  added_by      uuid NOT NULL,
  added_at      timestamptz NOT NULL DEFAULT now(),
  revoked_by    uuid,
  revoked_at    timestamptz,
  CHECK (key_id = substr(encode(sha256(public_key), 'hex'), 1, 16)),
  CHECK ((revoked_at IS NULL) = (revoked_by IS NULL)),
  UNIQUE (publisher, key_id)
);
CREATE INDEX trusted_publisher_key_idx ON trusted_publisher (key_id);

-- The only change ever allowed is a revocation (revoked_at/revoked_by from NULL to set); nothing else.
CREATE FUNCTION gnosis_trusted_publisher_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.revoked_at IS NOT NULL
     OR NEW.revoked_at IS NULL
     OR (NEW.publisher_id, NEW.publisher, NEW.key_id, NEW.public_key, NEW.note, NEW.added_by, NEW.added_at)
        IS DISTINCT FROM
        (OLD.publisher_id, OLD.publisher, OLD.key_id, OLD.public_key, OLD.note, OLD.added_by, OLD.added_at)
  THEN
    RAISE EXCEPTION 'trusted_publisher rows can only be revoked, once' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER trusted_publisher_revoke_only BEFORE UPDATE ON trusted_publisher
  FOR EACH ROW EXECUTE FUNCTION gnosis_trusted_publisher_guard();

-- Entities merged into any of p_members, directly or through a chain (bounded depth), each attributed to the
-- member it ends in. SECURITY DEFINER so the policy check sees merges regardless of the caller's row-level
-- security; it returns ids only (the caller then fails closed on ids it cannot see), and nothing outside a
-- request context.
CREATE FUNCTION gnosis_merged_into(p_members uuid[])
RETURNS TABLE (entity_id uuid, member_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH RECURSIVE merged(entity_id, member_id, depth) AS (
    SELECT e.entity_id, e.merged_into, 1
    FROM knowledge_entity e
    WHERE e.merged_into = ANY (p_members) AND gnosis_ctx_active()
    UNION
    SELECT e.entity_id, m.member_id, m.depth + 1
    FROM knowledge_entity e JOIN merged m ON e.merged_into = m.entity_id
    WHERE m.depth < 32
  )
  SELECT DISTINCT entity_id, member_id FROM merged WHERE entity_id <> ALL (p_members)
$$;
