-- Knowledge packages: build/publish/withdraw bookkeeping and immutability guards.
-- docs/architecture/01 DR-07 (immutable package versions), 02 §6 (SemVer), 11 §5 (withdraw = rollback).

-- DISCARDED: a validated build that was replaced by a newer build before publication.
ALTER TABLE package_version DROP CONSTRAINT package_version_status_check;
ALTER TABLE package_version ADD CONSTRAINT package_version_status_check
  CHECK (status IN ('BUILDING','VALIDATING','VALIDATION_FAILED','DISCARDED','PUBLISHED','WITHDRAWN'));

ALTER TABLE knowledge_package
  ADD COLUMN title      text,
  ADD COLUMN created_by uuid,
  ADD COLUMN created_at timestamptz NOT NULL DEFAULT now(),
  ADD CONSTRAINT knowledge_package_code_check CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$'),
  ADD CONSTRAINT knowledge_package_anchor_check CHECK (
    (scope = 'SITE') = (tenant_id IS NOT NULL AND environment_id IS NOT NULL)
    AND (scope <> 'GENERIC' OR (tenant_id IS NULL AND product_id IS NULL))
    AND (scope <> 'PRODUCT' OR product_id IS NOT NULL)
    AND (scope <> 'SVARM_INTERNAL' OR tenant_id IS NULL));

ALTER TABLE package_version
  ADD COLUMN built_by         uuid,
  ADD COLUMN built_at         timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN changes          jsonb NOT NULL DEFAULT '{}',
  ADD COLUMN validation       jsonb NOT NULL DEFAULT '{}',
  ADD COLUMN withdrawn_by     uuid,
  ADD COLUMN withdrawn_at     timestamptz,
  ADD COLUMN withdrawn_reason text,
  ADD CONSTRAINT package_version_withdrawn_check CHECK (
    status <> 'WITHDRAWN' OR (withdrawn_by IS NOT NULL AND withdrawn_at IS NOT NULL
                              AND coalesce(length(withdrawn_reason), 0) > 0));

ALTER TABLE package_member
  ADD CONSTRAINT package_member_entity_unique UNIQUE (package_version_id, entity_version_id);
CREATE INDEX package_version_package_idx ON package_version (package_id, status);

-- Package version state machine and immutability.
CREATE FUNCTION gnosis_check_package_version() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'BUILDING' THEN
      RAISE EXCEPTION 'package versions start in BUILDING' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.package_id <> OLD.package_id OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
     OR NEW.semver <> OLD.semver OR NEW.built_by IS DISTINCT FROM OLD.built_by
     OR NEW.built_at <> OLD.built_at THEN
    RAISE EXCEPTION 'package version identity is immutable' USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.status <> 'BUILDING' AND (NEW.manifest_sha256 IS DISTINCT FROM OLD.manifest_sha256
     OR NEW.base_versions <> OLD.base_versions OR NEW.changes <> OLD.changes
     OR NEW.validation <> OLD.validation) THEN
    RAISE EXCEPTION 'package version content is immutable once built' USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.status = 'PUBLISHED' AND (NEW.published_by IS DISTINCT FROM OLD.published_by
     OR NEW.published_at IS DISTINCT FROM OLD.published_at) THEN
    RAISE EXCEPTION 'publication record is immutable' USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status <> OLD.status AND NOT (
       (OLD.status = 'BUILDING'   AND NEW.status IN ('VALIDATING','VALIDATION_FAILED'))
    OR (OLD.status = 'VALIDATING' AND NEW.status IN ('PUBLISHED','VALIDATION_FAILED','DISCARDED'))
    OR (OLD.status = 'PUBLISHED'  AND NEW.status = 'WITHDRAWN')) THEN
    RAISE EXCEPTION 'package version transition % -> % is not allowed', OLD.status, NEW.status
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status = OLD.status AND OLD.status IN ('VALIDATION_FAILED','DISCARDED','WITHDRAWN') THEN
    RAISE EXCEPTION 'package version % is final', OLD.status USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status IN ('VALIDATING','PUBLISHED') AND NEW.manifest_sha256 IS NULL THEN
    RAISE EXCEPTION 'a built package version needs a manifest hash' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER package_version_guard BEFORE INSERT OR UPDATE ON package_version
  FOR EACH ROW EXECUTE FUNCTION gnosis_check_package_version();

-- Members are written once, while the version is BUILDING, and never changed.
CREATE FUNCTION gnosis_check_package_member() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE st text;
BEGIN
  IF TG_OP <> 'INSERT' THEN
    RAISE EXCEPTION 'package members are immutable' USING ERRCODE = 'insufficient_privilege';
  END IF;
  SELECT status INTO st FROM package_version WHERE package_version_id = NEW.package_version_id;
  IF st IS DISTINCT FROM 'BUILDING' THEN
    RAISE EXCEPTION 'members can only be added while the version is BUILDING' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER package_member_guard BEFORE INSERT OR UPDATE OR DELETE ON package_member
  FOR EACH ROW EXECUTE FUNCTION gnosis_check_package_member();

-- Package definitions: scope, tenant and anchors never change after creation.
CREATE FUNCTION gnosis_check_package() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR NEW.scope <> OLD.scope OR NEW.code <> OLD.code
     OR NEW.environment_id IS DISTINCT FROM OLD.environment_id
     OR NEW.product_id IS DISTINCT FROM OLD.product_id THEN
    RAISE EXCEPTION 'package identity is immutable' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER knowledge_package_guard BEFORE UPDATE ON knowledge_package
  FOR EACH ROW EXECUTE FUNCTION gnosis_check_package();
