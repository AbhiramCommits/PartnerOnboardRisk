-- PartnerOnboardRisk warehouse schema.
-- Dates are ISO-8601 TEXT so SQLite date functions work without conversion.
PRAGMA foreign_keys = ON;

DROP TABLE IF EXISTS seeded_failures;
DROP TABLE IF EXISTS access_grants;
DROP TABLE IF EXISTS invoices;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS onboarding_docs;
DROP TABLE IF EXISTS partners;

CREATE TABLE partners (
    partner_id              TEXT PRIMARY KEY,
    legal_name              TEXT NOT NULL,
    dba_name                TEXT NOT NULL,
    tax_id                  TEXT NOT NULL,
    country                 TEXT NOT NULL,
    region                  TEXT NOT NULL,
    channel                 TEXT NOT NULL CHECK (channel IN
                              ('authorized_dealer', 'master_agent', 'retail_kiosk')),
    onboarded_date          TEXT NOT NULL,
    status                  TEXT NOT NULL,
    annual_contract_value   REAL NOT NULL CHECK (annual_contract_value >= 0)
);

CREATE TABLE onboarding_docs (
    doc_id          TEXT PRIMARY KEY,
    partner_id      TEXT NOT NULL REFERENCES partners(partner_id),
    doc_type        TEXT NOT NULL CHECK (doc_type IN
                      ('W9', 'BUSINESS_LICENSE', 'INSURANCE_COI',
                       'SIGNED_DEALER_AGREEMENT', 'BANK_LETTER')),
    submitted_date  TEXT,
    expiry_date     TEXT,
    raw_text        TEXT NOT NULL DEFAULT '',
    file_state      TEXT NOT NULL CHECK (file_state IN ('received', 'missing', 'illegible'))
);

CREATE TABLE orders (
    order_id            TEXT PRIMARY KEY,
    partner_id          TEXT NOT NULL REFERENCES partners(partner_id),
    order_date          TEXT NOT NULL,
    device_units        INTEGER NOT NULL CHECK (device_units > 0),
    amount              REAL NOT NULL CHECK (amount >= 0),
    created_by_user     TEXT NOT NULL,
    approved_by_user    TEXT NOT NULL
);

CREATE TABLE invoices (
    invoice_id      TEXT PRIMARY KEY,
    partner_id      TEXT NOT NULL REFERENCES partners(partner_id),
    order_id        TEXT NOT NULL REFERENCES orders(order_id),
    invoice_date    TEXT NOT NULL,
    amount          REAL NOT NULL CHECK (amount >= 0),
    paid_date       TEXT,
    days_past_due   INTEGER NOT NULL DEFAULT 0 CHECK (days_past_due >= 0)
);

CREATE TABLE access_grants (
    grant_id        TEXT PRIMARY KEY,
    partner_id      TEXT NOT NULL REFERENCES partners(partner_id),
    user_id         TEXT NOT NULL,
    system          TEXT NOT NULL CHECK (system IN
                      ('ORDER_PORTAL', 'INVOICE_HUB', 'CREDIT_TOOL', 'ADMIN_CONSOLE')),
    role            TEXT NOT NULL,
    granted_date    TEXT NOT NULL,
    last_login_date TEXT,
    revoked_date    TEXT
);

CREATE TABLE seeded_failures (
    partner_id      TEXT NOT NULL REFERENCES partners(partner_id),
    failure_type    TEXT NOT NULL,
    detail          TEXT NOT NULL
);

CREATE INDEX idx_docs_partner       ON onboarding_docs(partner_id);
CREATE INDEX idx_docs_type          ON onboarding_docs(partner_id, doc_type);
CREATE INDEX idx_docs_expiry        ON onboarding_docs(expiry_date);
CREATE INDEX idx_orders_partner     ON orders(partner_id);
CREATE INDEX idx_orders_users       ON orders(created_by_user, approved_by_user);
CREATE INDEX idx_invoices_partner   ON invoices(partner_id);
CREATE INDEX idx_invoices_order     ON invoices(order_id);
CREATE INDEX idx_invoices_dpd       ON invoices(days_past_due);
CREATE INDEX idx_grants_partner     ON access_grants(partner_id);
CREATE INDEX idx_grants_user        ON access_grants(user_id, system);
CREATE INDEX idx_grants_active      ON access_grants(revoked_date, last_login_date);
CREATE INDEX idx_partners_taxid     ON partners(tax_id);
CREATE INDEX idx_partners_name      ON partners(legal_name);
CREATE INDEX idx_seeded_type        ON seeded_failures(failure_type);
