#!/bin/sh
# A small sample core-banking database so database discovery can be tried out of the box.
# Connection URL for discovery: postgresql://sample_reader:sample-reader@postgres:5432/sample_bank
# Set GNOSIS_SAMPLE_BANK=false to skip it.
set -eu
[ "${GNOSIS_SAMPLE_BANK:-true}" = "true" ] || exit 0
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE ROLE sample_reader LOGIN PASSWORD 'sample-reader';
CREATE DATABASE sample_bank;
SQL
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname sample_bank <<'SQL'
CREATE SCHEMA core;
COMMENT ON SCHEMA core IS 'Core banking tables (sample)';

CREATE TABLE core.customer (
  customer_id     bigint PRIMARY KEY,
  short_name      text NOT NULL,
  sector          int NOT NULL,
  residence       char(2) NOT NULL,
  kyc_status      text NOT NULL DEFAULT 'PENDING',
  opened_on       date NOT NULL
);
COMMENT ON TABLE core.customer IS 'Bank customers (natural persons and legal entities); one row per customer.';
COMMENT ON COLUMN core.customer.sector IS 'Customer sector code: 1000-1999 individuals, 2000-2999 corporates, 3000+ financial institutions.';
COMMENT ON COLUMN core.customer.residence IS 'ISO 3166 country of residence, used for regulatory reporting.';
COMMENT ON COLUMN core.customer.kyc_status IS 'Know-your-customer status: PENDING, VERIFIED, EXPIRED. Accounts cannot be opened unless VERIFIED.';

CREATE TABLE core.account (
  account_no      text PRIMARY KEY,
  customer_id     bigint NOT NULL REFERENCES core.customer,
  category        int NOT NULL,
  currency        char(3) NOT NULL,
  working_balance numeric(18,2) NOT NULL DEFAULT 0,
  online_cleared  numeric(18,2) NOT NULL DEFAULT 0,
  opened_on       date NOT NULL,
  closed_on       date
);
COMMENT ON TABLE core.account IS 'Current and savings accounts; one row per account.';
COMMENT ON COLUMN core.account.category IS 'Product category: 1001 current account, 6001 savings. Drives GL mapping.';
COMMENT ON COLUMN core.account.working_balance IS 'Balance including unauthorised and uncleared movements; not the available balance.';
COMMENT ON COLUMN core.account.online_cleared IS 'Cleared balance available for withdrawal (excludes uncleared cheques).';

CREATE TABLE core.loan (
  loan_id           text PRIMARY KEY,
  customer_id       bigint NOT NULL REFERENCES core.customer,
  product           text NOT NULL,
  currency          char(3) NOT NULL,
  principal_amount  numeric(18,2) NOT NULL,
  outstanding_principal numeric(18,2) NOT NULL,
  interest_rate     numeric(9,6) NOT NULL,
  day_basis         text NOT NULL DEFAULT 'ACT/360',
  value_date        date NOT NULL,
  maturity_date     date NOT NULL,
  arrears_status    text NOT NULL DEFAULT 'CURRENT'
);
COMMENT ON TABLE core.loan IS 'Loan contracts; one row per loan arrangement.';
COMMENT ON COLUMN core.loan.outstanding_principal IS 'Principal still owed, excluding accrued interest, fees and penalties.';
COMMENT ON COLUMN core.loan.day_basis IS 'Interest day-count convention used for accrual (ACT/360, ACT/365, 30/360).';
COMMENT ON COLUMN core.loan.arrears_status IS 'CURRENT, OVERDUE (1-89 days past due) or NAB (non-accrual basis, 90+ days).';

CREATE TABLE core.repayment_schedule (
  loan_id         text NOT NULL REFERENCES core.loan,
  due_date        date NOT NULL,
  principal_due   numeric(18,2) NOT NULL,
  interest_due    numeric(18,2) NOT NULL,
  paid            boolean NOT NULL DEFAULT false,
  PRIMARY KEY (loan_id, due_date)
);
COMMENT ON TABLE core.repayment_schedule IS 'Instalments of a loan; one row per due date.';

CREATE TABLE core.gl_posting (
  posting_id      bigserial PRIMARY KEY,
  booking_date    date NOT NULL,
  value_date      date NOT NULL,
  gl_line         text NOT NULL,
  account_no      text REFERENCES core.account,
  amount_lcy      numeric(18,2) NOT NULL,
  sign            char(1) NOT NULL CHECK (sign IN ('D','C')),
  system_id       text NOT NULL
);
COMMENT ON TABLE core.gl_posting IS 'Accounting entries posted to the general ledger by the close-of-business batch.';
COMMENT ON COLUMN core.gl_posting.amount_lcy IS 'Amount in local currency; foreign-currency amounts are converted at the mid rate of the booking date.';
COMMENT ON COLUMN core.gl_posting.system_id IS 'Originating application, e.g. AC (accounts), LD (loans), FT (funds transfer).';

CREATE VIEW core.loans_in_arrears AS
  SELECT l.loan_id, l.customer_id, l.outstanding_principal, l.arrears_status
  FROM core.loan l WHERE l.arrears_status <> 'CURRENT';
COMMENT ON VIEW core.loans_in_arrears IS 'Loans that are overdue or on non-accrual basis.';

GRANT CONNECT ON DATABASE sample_bank TO sample_reader;
GRANT USAGE ON SCHEMA core TO sample_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA core TO sample_reader;
SQL
