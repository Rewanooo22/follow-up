-- Background analysis queue (suggestions only). Rows never touch cases, deadlines, assignments or the outbox.
CREATE TABLE ai_queue (
  id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), requested_utc TEXT NOT NULL, requested_by TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','done','dead')),
  attempts INTEGER NOT NULL DEFAULT 0, next_attempt_utc TEXT NOT NULL, last_error TEXT, finished_utc TEXT,
  synthetic INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX ux_ai_queue_one_pending ON ai_queue(case_id) WHERE state='pending';
CREATE INDEX ix_ai_queue_due ON ai_queue(state, next_attempt_utc);
