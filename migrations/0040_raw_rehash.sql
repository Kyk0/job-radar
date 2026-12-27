-- Old name (hash) of a raw file -> its name after cleaning. Equal if nothing had to be removed.
-- It is also the progress list of pipeline/scrub_old.py: one row per file and version of the rules.
CREATE TABLE raw_rehash (
  old_sha text NOT NULL,
  version int NOT NULL,
  new_sha text,                        -- NULL: not a text file, deleted
  done_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (old_sha, version)
);
