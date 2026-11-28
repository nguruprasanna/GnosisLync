-- GnosisLync migration 0003 — product readiness: catalogues, local accounts, capture drafts, sources.
--
-- * Seeds the knowledge-kind catalogue (with the field definitions the Studio widgets render), knowledge
--   domains, licence policies and core-banking products, so a fresh installation can take knowledge at once.
-- * app_user: local accounts until the Svarm IdP (OIDC) is available. Password hashes are only readable via
--   the SECURITY DEFINER login function; the application role sees accounts through RLS (self or admins).
-- * capture_draft: the inbox. Every proposal from a widget, document, chat or discovery lands here first;
--   a person curates it and sends it into the review workflow (change sets), where it is approved by people.
-- Executed by the schema owner, verbatim (no placeholders).

-- ===================================================================== catalogues
CREATE TABLE knowledge_domain (
  code         text PRIMARY KEY CHECK (code ~ '^[A-Z][A-Z0-9_]*$'),
  name         text NOT NULL,
  description  text NOT NULL DEFAULT ''
);

ALTER TABLE entity_kind ADD COLUMN display_name text;
ALTER TABLE entity_kind ADD COLUMN description  text NOT NULL DEFAULT '';
ALTER TABLE entity_kind ADD COLUMN icon         text NOT NULL DEFAULT 'note';
ALTER TABLE entity_kind ADD COLUMN sort_order   int  NOT NULL DEFAULT 100;

INSERT INTO knowledge_domain (code, name, description) VALUES
  ('GENERAL',       'General banking',          'Cross-cutting banking knowledge'),
  ('LENDING',       'Lending',                  'Loans, arrangements, schedules, collateral'),
  ('DEPOSITS',      'Deposits & accounts',      'Current, savings and term deposit accounts'),
  ('PAYMENTS',      'Payments',                 'Payment orders, clearing, SWIFT/SEPA'),
  ('INTEREST_FEES', 'Interest, fees & charges', 'Accrual, capitalisation, charges'),
  ('GL',            'General ledger',           'Chart of accounts, GL postings'),
  ('ACCOUNTING',    'Accounting',               'Accounting rules, entries, IFRS'),
  ('RECON',         'Reconciliation',           'Reconciliation of balances and movements'),
  ('REGULATORY',    'Regulatory',               'Regulatory reporting and compliance'),
  ('REPORTING',     'Reporting',                'Management and operational reporting'),
  ('TREASURY',      'Treasury',                 'FX, money market, liquidity'),
  ('CUSTOMER',      'Customer',                 'Customer data, KYC, onboarding'),
  ('RISK',          'Risk',                     'Credit, market and operational risk'),
  ('DATA',          'Data',                     'Data models, tables, fields'),
  ('RUNTIME',       'Runtime & technical',      'Batch/COB, jobs, technical behaviour'),
  ('TAXONOMY',      'Taxonomy',                 'Classification and structure of knowledge')
ON CONFLICT (code) DO NOTHING;

-- attr_schema drives the Studio widgets: {"fields": [{"key", "label", "type", "help", "options"?}]}
-- types: text | textarea | number | select | list (one value per line)
INSERT INTO entity_kind (kind, allowed_scopes, pack, display_name, description, icon, sort_order, attr_schema) VALUES
  ('glossary_term', '{GENERIC,PRODUCT,SITE}', 'banking_core', 'Glossary term',
   'A word or abbreviation and what it means in your bank or product.', 'book', 10,
   '{"fields":[{"key":"synonyms","label":"Synonyms / abbreviations","type":"list","help":"One per line"},
               {"key":"example","label":"Example of use","type":"textarea"}]}'),
  ('banking_concept', '{GENERIC,PRODUCT}', 'banking_core', 'Banking concept',
   'A business concept such as principal outstanding, value date or arrears.', 'bulb', 20,
   '{"fields":[{"key":"synonyms","label":"Synonyms","type":"list"},
               {"key":"related_concepts","label":"Related concepts","type":"list"},
               {"key":"example","label":"Worked example","type":"textarea"}]}'),
  ('business_rule', '{GENERIC,PRODUCT,SITE}', 'site_core', 'Business rule',
   'A rule the bank or product applies: when something happens, what must or must not happen.', 'rule', 30,
   '{"fields":[{"key":"condition","label":"When (condition)","type":"textarea"},
               {"key":"outcome","label":"Then (outcome)","type":"textarea"},
               {"key":"exceptions","label":"Exceptions","type":"textarea"},
               {"key":"source_reference","label":"Source / policy reference","type":"text"}]}'),
  ('calculation', '{GENERIC,PRODUCT,SITE}', 'banking_core', 'Calculation',
   'How a figure is calculated: formula, inputs, rounding and day-count conventions.', 'calc', 40,
   '{"fields":[{"key":"formula","label":"Formula","type":"text","help":"e.g. principal * rate * days / 360"},
               {"key":"inputs","label":"Inputs","type":"list","help":"One input per line"},
               {"key":"day_count","label":"Day count","type":"select","options":["","ACT/360","ACT/365","ACT/ACT","30/360"]},
               {"key":"rounding","label":"Rounding","type":"text"},
               {"key":"example","label":"Worked example","type":"textarea"}]}'),
  ('process', '{GENERIC,PRODUCT,SITE}', 'banking_core', 'Process / procedure',
   'A business or operational process, step by step, with the people or systems involved.', 'flow', 50,
   '{"fields":[{"key":"steps","label":"Steps","type":"list","help":"One step per line"},
               {"key":"actors","label":"Who / which systems","type":"list"},
               {"key":"frequency","label":"Frequency","type":"select","options":["","Ad hoc","Intraday","Daily (COB)","Weekly","Monthly","Quarterly","Yearly"]},
               {"key":"controls","label":"Controls","type":"textarea"}]}'),
  ('site_rule', '{SITE}', 'site_core', 'Site configuration rule',
   'How your installation is configured or customised, and why.', 'gear', 60,
   '{"fields":[{"key":"application","label":"Application / table","type":"text","help":"e.g. AA.PRODUCT.DESIGNER"},
               {"key":"setting","label":"Setting / record","type":"text"},
               {"key":"value","label":"Value","type":"text"},
               {"key":"reason","label":"Why it is configured this way","type":"textarea"}]}'),
  ('schema_object', '{SITE}', 'site_core', 'Table / file',
   'A database table, view or T24 file and what it holds.', 'table', 70,
   '{"fields":[{"key":"object_type","label":"Type","type":"select","options":["","TABLE","VIEW","T24_FILE","OTHER"]},
               {"key":"schema","label":"Schema / owner","type":"text"},
               {"key":"row_meaning","label":"One row represents","type":"text"}]}'),
  ('site_field', '{SITE}', 'site_core', 'Field / column',
   'A field or column and its meaning in your installation.', 'field', 80,
   '{"fields":[{"key":"table","label":"Table / file","type":"text"},
               {"key":"data_type","label":"Data type","type":"text"},
               {"key":"allowed_values","label":"Allowed values","type":"list"},
               {"key":"example_value","label":"Example value","type":"text"}]}'),
  ('mapping', '{PRODUCT,SITE}', 'site_core', 'Data mapping',
   'How a source field maps to a target (report, interface, data model).', 'map', 90,
   '{"fields":[{"key":"source","label":"Source","type":"text"},
               {"key":"target","label":"Target","type":"text"},
               {"key":"transformation","label":"Transformation","type":"textarea"}]}'),
  ('regulation', '{GENERIC,PRODUCT,SITE}', 'banking_core', 'Regulation / requirement',
   'A regulatory or compliance requirement and how it applies.', 'law', 100,
   '{"fields":[{"key":"regulator","label":"Regulator / standard","type":"text"},
               {"key":"reference","label":"Article / reference","type":"text"},
               {"key":"applies_to","label":"Applies to","type":"textarea"}]}'),
  ('faq', '{GENERIC,PRODUCT,SITE}', 'banking_core', 'Question & answer',
   'A question people ask and the agreed answer.', 'chat', 110,
   '{"fields":[{"key":"question","label":"Question","type":"textarea"}]}')
ON CONFLICT (kind) DO UPDATE SET
  allowed_scopes = (SELECT array_agg(DISTINCT s ORDER BY s)
                    FROM unnest(entity_kind.allowed_scopes || EXCLUDED.allowed_scopes) AS s),
  display_name = EXCLUDED.display_name, description = EXCLUDED.description, icon = EXCLUDED.icon,
  sort_order = EXCLUDED.sort_order, attr_schema = EXCLUDED.attr_schema;

INSERT INTO licence_policy (licence_id, name, owner, cross_client_reuse, disclosure_policy, attribution_text,
                            external_llm_allowed, contract_ref) VALUES
  ('0c6b1a3e-1d2f-4c5b-9a8e-000000000001', 'Bank internal document', 'Client', false,
   'INTERNAL_ONLY', NULL, false, NULL),
  ('0c6b1a3e-1d2f-4c5b-9a8e-000000000002', 'Bank internal document (AI processing allowed)', 'Client', false,
   'SYNTHESIS_ONLY', NULL, true, NULL),
  ('0c6b1a3e-1d2f-4c5b-9a8e-000000000003', 'Svarm authored', 'Svarm', true,
   'VERBATIM_ALLOWED', 'Svarm', true, NULL),
  ('0c6b1a3e-1d2f-4c5b-9a8e-000000000004', 'Public / published material', 'Publisher', true,
   'SHORT_QUOTE_WITH_ATTRIBUTION', NULL, true, NULL)
ON CONFLICT (licence_id) DO NOTHING;

INSERT INTO product (code, vendor, pack_module) VALUES
  ('TEMENOS_TRANSACT', 'Temenos', 'gnosis.packs.temenos_transact'),
  ('OTHER_CORE', 'Other', 'gnosis.packs.generic')
ON CONFLICT (code) DO NOTHING;
INSERT INTO product_release (product_id, code, ordinal)
SELECT p.product_id, r.code, r.ordinal FROM product p
CROSS JOIN (VALUES ('R19', 19), ('R20', 20), ('R21', 21), ('R22', 22), ('R23', 23), ('R24', 24),
                   ('R25', 25)) AS r(code, ordinal)
WHERE p.code = 'TEMENOS_TRANSACT'
ON CONFLICT DO NOTHING;
INSERT INTO product_release (product_id, code, ordinal)
SELECT product_id, 'CURRENT', 1 FROM product WHERE code = 'OTHER_CORE'
ON CONFLICT DO NOTHING;

-- ===================================================================== local accounts
CREATE TABLE app_user (
  user_id        uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  username       text UNIQUE NOT NULL CHECK (username ~ '^[a-z0-9][a-z0-9._@-]{1,63}$'),
  display_name   text NOT NULL,
  email          text,
  password_hash  text NOT NULL,
  is_admin       boolean NOT NULL DEFAULT false,
  shared_write   boolean NOT NULL DEFAULT false,
  human          boolean NOT NULL DEFAULT true,
  roles          text[] NOT NULL DEFAULT '{}',
  tenant_ids     uuid[] NOT NULL DEFAULT '{}',
  active         boolean NOT NULL DEFAULT true,
  token_version  int NOT NULL DEFAULT 1,
  created_at     timestamptz NOT NULL DEFAULT now(),
  last_login_at  timestamptz,
  -- administrators manage shared catalogues and topology, which needs shared-write in the database
  CHECK (NOT is_admin OR shared_write)
);

-- Login: the only way to read a password hash. Returns tenant codes so tokens can carry entitlements.
CREATE FUNCTION gnosis_login_lookup(p_username text)
RETURNS TABLE (user_id uuid, username text, display_name text, password_hash text, is_admin boolean,
               shared_write boolean, human boolean, roles text[], active boolean, token_version int,
               tenants jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT u.user_id, u.username, u.display_name, u.password_hash, u.is_admin, u.shared_write, u.human,
         u.roles, u.active, u.token_version,
         coalesce((SELECT jsonb_object_agg(t.code, t.tenant_id) FROM tenant t
                   WHERE t.tenant_id = ANY (u.tenant_ids)), '{}'::jsonb)
  FROM app_user u WHERE u.username = lower(p_username)
$$;

-- Per-request revocation check (deactivated user or bumped token version).
CREATE FUNCTION gnosis_token_valid(p_user uuid, p_version int) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM app_user WHERE user_id = p_user AND active AND token_version = p_version)
$$;

CREATE FUNCTION gnosis_record_login(p_user uuid) RETURNS void
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE app_user SET last_login_at = now() WHERE user_id = p_user
$$;

-- First start: create the initial administrator only while there are no accounts at all.
CREATE FUNCTION gnosis_bootstrap_admin(p_username text, p_display text, p_hash text) RETURNS boolean
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  LOCK TABLE app_user IN EXCLUSIVE MODE;
  IF EXISTS (SELECT 1 FROM app_user) THEN
    RETURN false;
  END IF;
  INSERT INTO app_user (username, display_name, password_hash, is_admin, shared_write, roles)
  VALUES (lower(p_username), p_display, p_hash, true, true,
          '{knowledge_steward,senior_knowledge_reviewer}');
  RETURN true;
END $$;

-- ===================================================================== capture drafts (inbox)
CREATE TABLE capture_draft (
  draft_id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid REFERENCES tenant,
  source           text NOT NULL CHECK (source IN ('FORM','CHAT','DOCUMENT','DISCOVERY','API')),
  batch_ref        text,
  artifact_id      uuid REFERENCES source_artifact,
  evidence_id      uuid REFERENCES evidence,
  excerpt          text,
  proposal         jsonb NOT NULL,
  status           text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','SENT','DISCARDED')),
  change_set_id    uuid REFERENCES change_set,
  note             text,
  created_by       uuid NOT NULL,
  created_by_name  text NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX capture_draft_status_idx ON capture_draft (status, created_at DESC);
CREATE INDEX capture_draft_batch_idx  ON capture_draft (batch_ref);

-- Documents: extracted text is kept with the artefact so candidates can be re-derived and quoted.
ALTER TABLE source_artifact ADD COLUMN original_filename text;
ALTER TABLE source_artifact ADD COLUMN size_bytes        bigint;
ALTER TABLE source_artifact ADD COLUMN text_object_key   text;
ALTER TABLE source_artifact ADD COLUMN stats             jsonb NOT NULL DEFAULT '{}';

-- Self-service password change (the caller verifies the current password through gnosis_login_lookup).
CREATE FUNCTION gnosis_change_password(p_user uuid, p_hash text) RETURNS void
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE app_user SET password_hash = p_hash, token_version = token_version + 1 WHERE user_id = p_user
$$;

-- Tenant codes are globally unique, but tenants are only visible to entitled principals.
CREATE FUNCTION gnosis_tenant_code_taken(p_code text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM tenant WHERE code = p_code)
$$;
