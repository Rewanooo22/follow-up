-- Provider items a mail source has already handed to intake successfully (Gmail message ids). Lets a poller skip
-- messages it has seen without downloading them again. Ids and a time only: no content. Pruned by retention.
CREATE TABLE source_items (
  source TEXT NOT NULL, provider_id TEXT NOT NULL, done_utc TEXT NOT NULL,
  PRIMARY KEY (source, provider_id)
);
CREATE INDEX ix_source_items_done ON source_items(done_utc);
