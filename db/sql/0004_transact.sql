-- GnosisLync migration 0004 — Temenos Transact (T24/TAFJ) knowledge and safe distribution.
--
-- * Knowledge kinds for Transact applications, fields and record formats. The canonical keys
--   (t24:ACCOUNT, t24:ACCOUNT>CATEGORY) are the same in every scope, so shared meaning and a client's own
--   structure join on the key.
-- * Licence "Temenos Transact metadata (client-licensed)": metadata read from a client's own Transact
--   installation. cross_client_reuse stays false until legal review clears sharing; while it is false,
--   such knowledge can neither be shared with all clients nor leave the instance in a package bundle.
-- * licence_override: a client (tenant) may have its own terms for a licence (e.g. a client whose own
--   Transact licence allows reuse); the override takes precedence over the global row for that client.
--   NULL columns inherit the global value.
-- * capture_draft.source gains PACKAGE (drafts created by importing a signed package bundle).
-- * package_import: one immutable row per imported bundle.
-- Executed by the schema owner, verbatim (no placeholders).

INSERT INTO entity_kind (kind, allowed_scopes, pack, display_name, description, icon, sort_order, attr_schema) VALUES
  ('t24_application', '{PRODUCT,SITE}', 'temenos_transact', 'Transact application',
   'A Temenos Transact application (file) and how it is stored in the database.', 'table', 200,
   '{"fields":[{"key":"tables","label":"Database tables","type":"list","help":"e.g. FBNK_ACCOUNT"},
               {"key":"company_mnemonics","label":"Company mnemonics","type":"list"},
               {"key":"storage","label":"Record storage","type":"select","options":["","JSON","XML"]},
               {"key":"view","label":"Database view","type":"text","help":"e.g. V_FBNK_ACCOUNT"},
               {"key":"field_count","label":"Number of fields","type":"number"}]}'),
  ('t24_field', '{PRODUCT,SITE}', 'temenos_transact', 'Transact field',
   'A field of a Transact application: its position, type and where to find it in the stored record.',
   'field', 210,
   '{"fields":[{"key":"application","label":"Application","type":"text","help":"e.g. ACCOUNT"},
               {"key":"field_no","label":"Field number","type":"text","help":"A number, or an expression for I/J descriptors"},
               {"key":"field_class","label":"Standard or user field","type":"select","options":["","SYS","USR"]},
               {"key":"sys_type","label":"Type","type":"select","options":["","D","I","J","C","P"],
                "help":"D data, I I-descriptor, J join"},
               {"key":"multiplicity","label":"Values","type":"select","options":["","SINGLE","MULTI","SUB"]},
               {"key":"local_ref_position","label":"Local reference position","type":"number"},
               {"key":"conversion","label":"Conversion","type":"text"},
               {"key":"display_format","label":"Display format","type":"text"},
               {"key":"related_file","label":"Related file","type":"text"},
               {"key":"expression","label":"Expression","type":"textarea"},
               {"key":"json_path","label":"JSON path","type":"text","help":"e.g. $.\"3\"[*]"},
               {"key":"xml_path","label":"XML path","type":"text"},
               {"key":"view_column","label":"View column","type":"text"}]}'),
  ('t24_record_format', '{PRODUCT}', 'temenos_transact', 'Transact record format',
   'How Transact records are laid out when stored as JSON or XML.', 'note', 220,
   '{"fields":[{"key":"storage","label":"Storage","type":"select","options":["","JSON","XML"]},
               {"key":"layout","label":"Layout","type":"textarea"},
               {"key":"example","label":"Example","type":"textarea"}]}')
ON CONFLICT (kind) DO UPDATE SET
  allowed_scopes = (SELECT array_agg(DISTINCT s ORDER BY s)
                    FROM unnest(entity_kind.allowed_scopes || EXCLUDED.allowed_scopes) AS s),
  pack = EXCLUDED.pack, display_name = EXCLUDED.display_name, description = EXCLUDED.description,
  icon = EXCLUDED.icon, sort_order = EXCLUDED.sort_order, attr_schema = EXCLUDED.attr_schema;

INSERT INTO licence_policy (licence_id, name, owner, cross_client_reuse, disclosure_policy, attribution_text,
                            external_llm_allowed, contract_ref) VALUES
  ('0c6b1a3e-1d2f-4c5b-9a8e-000000000005', 'Temenos Transact metadata (client-licensed)', 'Temenos', false,
   'SYNTHESIS_ONLY', NULL, false, NULL)
ON CONFLICT (licence_id) DO NOTHING;

CREATE TABLE licence_override (
  licence_id           uuid NOT NULL REFERENCES licence_policy,
  tenant_id            uuid NOT NULL REFERENCES tenant,
  cross_client_reuse   boolean,
  disclosure_policy    text CHECK (disclosure_policy IN
                       ('VERBATIM_ALLOWED','SHORT_QUOTE_WITH_ATTRIBUTION','SYNTHESIS_ONLY','INTERNAL_ONLY')),
  external_llm_allowed boolean,
  updated_by           uuid NOT NULL,
  updated_at           timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (licence_id, tenant_id)
);

-- The licence as it applies to one client: its override (if any) over the global row. SECURITY DEFINER so
-- policy checks (e.g. a central export requested by another client's service account) see every client's
-- override regardless of the caller's row-level security. Returns only the effective terms, and nothing
-- outside a request context (same rule as the row-level security policies).
CREATE FUNCTION gnosis_effective_licence(p_licence uuid, p_tenant uuid)
RETURNS TABLE (licence_id uuid, name text, owner text, cross_client_reuse boolean, disclosure_policy text,
               external_llm_allowed boolean, overridden boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT l.licence_id, l.name, l.owner,
         coalesce(o.cross_client_reuse, l.cross_client_reuse),
         coalesce(o.disclosure_policy, l.disclosure_policy),
         coalesce(o.external_llm_allowed, l.external_llm_allowed),
         o.tenant_id IS NOT NULL
  FROM licence_policy l
  LEFT JOIN licence_override o ON o.licence_id = l.licence_id AND o.tenant_id = p_tenant
  WHERE l.licence_id = p_licence AND gnosis_ctx_active()
$$;

-- R26: Transact sources default to JSON record storage from this release on (earlier releases: XML).
INSERT INTO product_release (product_id, code, ordinal)
SELECT product_id, 'R26', 26 FROM product WHERE code = 'TEMENOS_TRANSACT'
ON CONFLICT DO NOTHING;

ALTER TABLE capture_draft DROP CONSTRAINT capture_draft_source_check;
ALTER TABLE capture_draft ADD CONSTRAINT capture_draft_source_check
  CHECK (source IN ('FORM','CHAT','DOCUMENT','DISCOVERY','API','PACKAGE'));

CREATE TABLE package_import (
  import_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      uuid REFERENCES tenant,
  publisher      text NOT NULL,
  key_id         text NOT NULL,
  package_code   text NOT NULL,
  semver         text NOT NULL,
  scope          text NOT NULL CHECK (scope IN ('GENERIC','PRODUCT')),
  product_code   text,
  bundle_sha256  bytea NOT NULL CHECK (length(bundle_sha256) = 32),
  batch_ref      text NOT NULL,
  stats          jsonb NOT NULL DEFAULT '{}',
  imported_by    uuid NOT NULL,
  imported_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX package_import_code_idx ON package_import (package_code, imported_at DESC);
