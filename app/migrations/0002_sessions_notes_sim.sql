ALTER TABLE cases ADD COLUMN sim_timer_start_utc TEXT;       -- D24 default A: separate simulated timer
ALTER TABLE outbox ADD COLUMN synthetic INTEGER NOT NULL DEFAULT 1;  -- every row in the local build is synthetic
ALTER TABLE refs ADD COLUMN synthetic INTEGER NOT NULL DEFAULT 1;
ALTER TABLE replies ADD COLUMN simulated INTEGER NOT NULL DEFAULT 1;
ALTER TABLE deadline_versions ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'manual';

CREATE TABLE case_notes (id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), ts_utc TEXT NOT NULL, author TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE assignments (id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), from_employee_id INTEGER, to_employee_id INTEGER, ts_utc TEXT NOT NULL, actor TEXT NOT NULL);
CREATE TABLE sessions (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), csrf TEXT NOT NULL,
  created_utc TEXT NOT NULL, last_seen_utc TEXT NOT NULL, expires_utc TEXT NOT NULL
);
CREATE TABLE login_attempts (id INTEGER PRIMARY KEY, key TEXT NOT NULL, ts_utc TEXT NOT NULL, ok INTEGER NOT NULL);
CREATE INDEX ix_login_attempts ON login_attempts(key, ts_utc);
CREATE INDEX ix_cases_status ON cases(status);
CREATE INDEX ix_cases_assignee ON cases(assigned_employee_id);
CREATE INDEX ix_events_case ON case_events(case_id, ts_utc);
CREATE INDEX ix_audit_ts ON audit_log(ts_utc);
CREATE INDEX ix_review_status ON review_items(status);
CREATE INDEX ix_outbox_state ON outbox(state);
CREATE TRIGGER trg_assignments_noupd BEFORE UPDATE ON assignments BEGIN SELECT RAISE(ABORT,'assignments is append-only'); END;
CREATE TRIGGER trg_assignments_nodel BEFORE DELETE ON assignments BEGIN SELECT RAISE(ABORT,'assignments is append-only'); END;
CREATE TRIGGER trg_notes_noupd BEFORE UPDATE ON case_notes BEGIN SELECT RAISE(ABORT,'case_notes is append-only'); END;
CREATE TRIGGER trg_notes_nodel BEFORE DELETE ON case_notes BEGIN SELECT RAISE(ABORT,'case_notes is append-only'); END;
