-- AI email-understanding results (suggestions only). Written by application code, never by a model.
CREATE TABLE email_understanding (
  id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), created_utc TEXT NOT NULL,
  created_by TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, processing_version TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('ok','failed','skipped')), duration_ms INTEGER, error TEXT,
  result_json TEXT,                       -- validated Understanding, built from already-masked text only
  review_status TEXT NOT NULL DEFAULT 'UNREVIEWED' CHECK (review_status IN ('UNREVIEWED','REVIEWED_BY_HUMAN')),
  synthetic INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX ix_understanding_case ON email_understanding(case_id, id);
CREATE TRIGGER trg_understanding_nodel BEFORE DELETE ON email_understanding BEGIN SELECT RAISE(ABORT,'email_understanding rows are not deleted by the application'); END;
