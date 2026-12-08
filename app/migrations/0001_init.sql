-- Schema. Written for SQLite for local tests. Types and constraints are kept portable to PostgreSQL,
-- but a PostgreSQL run has NOT been tested (no PostgreSQL server was available). Timestamps are UTC ISO-8601 text.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_utc TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, pw_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('Admin','Reviewer','Viewer')),
  active INTEGER NOT NULL DEFAULT 1, failed_logins INTEGER NOT NULL DEFAULT 0, locked_until_utc TEXT,
  created_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS employees (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
  manager_id INTEGER REFERENCES employees(id), is_manager INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1, created_utc TEXT NOT NULL
);

-- source mailbox (forwarded-from address inside the company) -> employee. Used only as evidence.
CREATE TABLE IF NOT EXISTS source_mailboxes (
  address TEXT PRIMARY KEY, employee_id INTEGER NOT NULL REFERENCES employees(id)
);

CREATE TABLE IF NOT EXISTS emails (            -- one logical email
  id INTEGER PRIMARY KEY, message_id TEXT NOT NULL UNIQUE, content_hash TEXT NOT NULL,
  from_addr TEXT, subject TEXT, body TEXT, body_masked_count INTEGER NOT NULL DEFAULT 0,
  sent_utc TEXT, received_utc TEXT NOT NULL, content_purged INTEGER NOT NULL DEFAULT 0, created_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_emails_hash ON emails(content_hash);

CREATE TABLE IF NOT EXISTS deliveries (        -- one copy as delivered to the Gmail account
  id INTEGER PRIMARY KEY, email_id INTEGER NOT NULL REFERENCES emails(id),
  provider_id TEXT NOT NULL UNIQUE, source_mailbox TEXT, to_json TEXT, cc_json TEXT, received_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS excluded_metadata ( -- C11.3: metadata only, no content
  id INTEGER PRIMARY KEY, message_id TEXT NOT NULL, provider_id TEXT UNIQUE, category TEXT NOT NULL,
  received_utc TEXT NOT NULL, created_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cases (
  id INTEGER PRIMARY KEY, case_code TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK (status IN ('NOT_REPLIED','REPLIED','IN_PROGRESS','RESOLVED')),
  subject TEXT, assigned_employee_id INTEGER REFERENCES employees(id),
  created_utc TEXT NOT NULL, timer_start_utc TEXT NOT NULL, resolved_utc TEXT, reopened_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS case_emails (
  case_id INTEGER NOT NULL REFERENCES cases(id), email_id INTEGER NOT NULL UNIQUE REFERENCES emails(id),
  PRIMARY KEY (case_id, email_id)
);

-- append only (triggers below)
CREATE TABLE IF NOT EXISTS case_events (
  id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), ts_utc TEXT NOT NULL,
  kind TEXT NOT NULL, actor TEXT NOT NULL, detail TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY, ts_utc TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT, detail TEXT
);

CREATE TABLE IF NOT EXISTS review_items (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, case_id INTEGER REFERENCES cases(id),
  email_id INTEGER REFERENCES emails(id), detail TEXT, status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done')),
  created_utc TEXT NOT NULL, resolved_utc TEXT, resolved_by TEXT, resolution TEXT
);

CREATE TABLE IF NOT EXISTS deadlines (         -- R12 / R13. Entered by a human; no AI extraction exists (deferred).
  id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), created_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deadline_versions (
  id INTEGER PRIMARY KEY, deadline_id INTEGER NOT NULL REFERENCES deadlines(id), version INTEGER NOT NULL,
  original_quote TEXT, source_email_id INTEGER REFERENCES emails(id), interpreted_utc TEXT,
  date_only INTEGER NOT NULL DEFAULT 0, validation_status TEXT NOT NULL CHECK (validation_status IN ('pending_review','confirmed','rejected')),
  justification TEXT, approver TEXT, created_utc TEXT NOT NULL, UNIQUE(deadline_id, version)
);

CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY, outbox_code TEXT NOT NULL UNIQUE, case_id INTEGER NOT NULL REFERENCES cases(id),
  employee_id INTEGER NOT NULL REFERENCES employees(id), kind TEXT NOT NULL DEFAULT 'reminder',
  state TEXT NOT NULL CHECK (state IN ('planned','simulated','approved_to_send','sending','sent_unconfirmed','sent_confirmed','failed_safe','needs_operator','cancelled')),
  message_id TEXT NOT NULL UNIQUE, subject TEXT, body TEXT, to_addr TEXT, cc_addr TEXT,
  due_utc TEXT NOT NULL, intent_utc TEXT NOT NULL, sent_utc TEXT, attempts INTEGER NOT NULL DEFAULT 0,
  reconcile_step INTEGER NOT NULL DEFAULT 0, next_reconcile_utc TEXT, content_purged INTEGER NOT NULL DEFAULT 0
);
-- one live reminder per case and due slot: duplicate prevention at database level
CREATE UNIQUE INDEX IF NOT EXISTS ux_outbox_case_due ON outbox(case_id, due_utc, kind);
CREATE TABLE IF NOT EXISTS outbox_events (
  id INTEGER PRIMARY KEY, outbox_id INTEGER NOT NULL REFERENCES outbox(id), ts_utc TEXT NOT NULL, from_state TEXT, to_state TEXT NOT NULL, note TEXT
);

CREATE TABLE IF NOT EXISTS refs (              -- single use, case bound, recipient bound
  id INTEGER PRIMARY KEY, ref_hash TEXT NOT NULL UNIQUE, case_id INTEGER NOT NULL REFERENCES cases(id),
  employee_id INTEGER NOT NULL REFERENCES employees(id), outbox_id INTEGER REFERENCES outbox(id),
  state TEXT NOT NULL CHECK (state IN ('active','used','revoked')), created_utc TEXT NOT NULL, used_utc TEXT
);
CREATE TABLE IF NOT EXISTS replies (
  id INTEGER PRIMARY KEY, message_id TEXT NOT NULL UNIQUE, from_addr TEXT, case_id INTEGER REFERENCES cases(id),
  accepted INTEGER NOT NULL, reason TEXT, checks_json TEXT, status_applied TEXT, received_utc TEXT NOT NULL, created_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_state (source TEXT PRIMARY KEY, last_ok_utc TEXT, last_error TEXT, last_error_utc TEXT, items_total INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS job_runs (
  id INTEGER PRIMARY KEY, job TEXT NOT NULL, started_utc TEXT NOT NULL, finished_utc TEXT, ok INTEGER, detail TEXT
);
CREATE TABLE IF NOT EXISTS api_usage (id INTEGER PRIMARY KEY, ts_utc TEXT NOT NULL, provider TEXT NOT NULL, cost_usd REAL NOT NULL, note TEXT);

-- history cannot be rewritten
CREATE TRIGGER IF NOT EXISTS trg_case_events_noupd BEFORE UPDATE ON case_events BEGIN SELECT RAISE(ABORT,'case_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_case_events_nodel BEFORE DELETE ON case_events BEGIN SELECT RAISE(ABORT,'case_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_audit_noupd BEFORE UPDATE ON audit_log BEGIN SELECT RAISE(ABORT,'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_audit_nodel BEFORE DELETE ON audit_log BEGIN SELECT RAISE(ABORT,'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_dv_noupd BEFORE UPDATE ON deadline_versions BEGIN SELECT RAISE(ABORT,'deadline_versions is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_dv_nodel BEFORE DELETE ON deadline_versions BEGIN SELECT RAISE(ABORT,'deadline_versions is append-only'); END;
