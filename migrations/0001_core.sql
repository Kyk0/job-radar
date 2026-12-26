CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE companies (
  id bigserial PRIMARY KEY,
  name text NOT NULL,
  name_norm text NOT NULL,             -- lower case, legal suffixes removed; used to link sources
  website text,
  country char(2),
  origin text NOT NULL,                -- where we learned about it: commoncrawl, wikidata, ...
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX companies_name_norm ON companies (name_norm);

-- One place where a company publishes jobs: a platform board or its own career page.
CREATE TABLE sources (
  id bigserial PRIMARY KEY,
  company_id bigint NOT NULL REFERENCES companies(id),
  kind text NOT NULL,                  -- greenhouse, lever, ashby, ..., career_page
  token text NOT NULL,                 -- board token, or the page URL for career_page
  host_key text NOT NULL,              -- rate limit bucket: one per platform, not per subdomain
  status text NOT NULL DEFAULT 'candidate'
    CHECK (status IN ('candidate','active','dead','blocked','disabled')),
  status_reason text,
  parser text NOT NULL,
  needs_js boolean NOT NULL DEFAULT false,
  config jsonb NOT NULL DEFAULT '{}',
  discovered_via text NOT NULL,
  consecutive_failures int NOT NULL DEFAULT 0,
  last_ok_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (kind, token)
);
CREATE INDEX sources_company ON sources (company_id);

CREATE TABLE runs (
  id bigserial PRIMARY KEY,
  kind text NOT NULL CHECK (kind IN ('live','archive','validate')),
  run_key text NOT NULL UNIQUE,        -- e.g. live:2026-12-25; starting the same run twice resumes it
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  status text NOT NULL DEFAULT 'running' CHECK (status IN ('running','done','failed')),
  stats jsonb NOT NULL DEFAULT '{}'
);

-- Durable crawl queue. A row is one logical request; every try is logged in request_attempts.
CREATE TABLE requests (
  id bigserial PRIMARY KEY,
  run_id bigint NOT NULL REFERENCES runs(id),
  source_id bigint REFERENCES sources(id),
  host_key text NOT NULL,
  url text NOT NULL,
  url_hash text GENERATED ALWAYS AS (md5(url)) STORED,
  purpose text NOT NULL DEFAULT 'listing',   -- listing, page, detail, archive
  meta jsonb NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','leased','done','failed','skipped')),
  attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  lease_until timestamptz,
  http_status int,
  error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (run_id, url_hash)
);
CREATE INDEX requests_claim ON requests (run_id, host_key, next_attempt_at, id) WHERE status IN ('pending','leased');

CREATE TABLE request_attempts (
  id bigserial PRIMARY KEY,
  request_id bigint NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
  attempt int NOT NULL,
  started_at timestamptz NOT NULL,
  elapsed_ms int NOT NULL,
  http_status int,
  bytes int,
  error text,
  UNIQUE (request_id, attempt)
);

-- The next free time slot per host. Kept in the database so several processes share one limit.
CREATE TABLE host_state (
  host_key text PRIMARY KEY,
  interval_s real NOT NULL DEFAULT 1.0,
  next_slot timestamptz NOT NULL DEFAULT now(),
  blocked_until timestamptz,
  consecutive_errors int NOT NULL DEFAULT 0
);

CREATE TABLE robots (
  host text PRIMARY KEY,               -- scheme://host
  fetched_at timestamptz NOT NULL,
  http_status int,
  body text,
  crawl_delay real
);

-- One downloaded response. The body lives on disk (zstd, named by its hash).
CREATE TABLE captures (
  id bigserial PRIMARY KEY,
  source_id bigint NOT NULL REFERENCES sources(id),
  run_id bigint REFERENCES runs(id),
  request_id bigint UNIQUE REFERENCES requests(id),
  origin text NOT NULL CHECK (origin IN ('live','archive')),
  archive_name text,                   -- commoncrawl crawl id or wayback
  page_type text NOT NULL,             -- feed, listing, detail
  url text NOT NULL,
  captured_at timestamptz NOT NULL,    -- live: time of download; archive: time in the archive record
  sha256 text NOT NULL,
  bytes int NOT NULL,
  content_type text,
  meta jsonb NOT NULL DEFAULT '{}',
  parse_status text NOT NULL DEFAULT 'pending' CHECK (parse_status IN ('pending','ok','error','empty')),
  parse_error text,
  parser_version text,
  jobs_found int,
  parsed_at timestamptz
);
CREATE INDEX captures_unparsed ON captures (id) WHERE parse_status = 'pending';
CREATE INDEX captures_source ON captures (source_id, captured_at);
CREATE UNIQUE INDEX captures_archive_once ON captures (source_id, archive_name, url, captured_at) WHERE origin = 'archive';

CREATE TABLE jobs (
  id bigserial PRIMARY KEY,
  source_id bigint NOT NULL REFERENCES sources(id),
  external_id text NOT NULL,
  requisition_id text,                 -- id shared by several postings of one opening, if the platform gives it
  url text NOT NULL,
  title text NOT NULL,
  title_norm text NOT NULL,
  location_raw text,
  location_norm text NOT NULL DEFAULT '',
  country char(2),
  remote boolean,
  workplace text,                      -- remote, hybrid, onsite
  level text,
  department text,
  employment_type text,
  salary_min numeric, salary_max numeric, salary_currency char(3), salary_period text,
  skills text[] NOT NULL DEFAULT '{}',
  description text,                    -- plain text with contact data removed
  desc_hash text,                      -- sha256 of the normalised text
  simhash bigint,
  published_at timestamptz,            -- as given by the platform
  source_updated_at timestamptz,
  first_seen_at timestamptz NOT NULL,  -- earliest capture, archive or live
  last_seen_at timestamptz NOT NULL,
  seen_live boolean NOT NULL DEFAULT false,
  is_open boolean NOT NULL DEFAULT false,
  closed_at timestamptz,               -- first live run in which the job was gone from a complete listing
  dup_group bigint,
  tsv tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('simple', coalesce(title,'')),'A') ||
    setweight(to_tsvector('english', left(coalesce(description,''),20000)),'C')) STORED,
  UNIQUE (source_id, external_id)
);
CREATE INDEX jobs_open_pub ON jobs (published_at DESC NULLS LAST, id DESC) WHERE is_open;
CREATE INDEX jobs_country ON jobs (country) WHERE is_open;
CREATE INDEX jobs_skills ON jobs USING gin (skills);
CREATE INDEX jobs_tsv ON jobs USING gin (tsv);
CREATE INDEX jobs_title_norm ON jobs (title_norm);
CREATE INDEX jobs_desc_hash ON jobs (desc_hash);
CREATE INDEX jobs_dup ON jobs (dup_group);

-- A job seen in a source on a day. Same day loaded twice = same row.
CREATE TABLE job_snapshots (
  job_id bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  snapshot_date date NOT NULL,
  origin text NOT NULL CHECK (origin IN ('live','archive')),
  captured_at timestamptz NOT NULL,
  capture_id bigint NOT NULL REFERENCES captures(id),
  title text NOT NULL,
  location_raw text,
  desc_hash text,
  source_updated_at timestamptz,
  PRIMARY KEY (job_id, snapshot_date, origin)
);
CREATE INDEX job_snapshots_date ON job_snapshots (snapshot_date);

-- A whole listing of a source on a day. Only complete=true may be used to say "this job was not there".
CREATE TABLE source_snapshots (
  source_id bigint NOT NULL REFERENCES sources(id),
  snapshot_date date NOT NULL,
  origin text NOT NULL CHECK (origin IN ('live','archive')),
  captured_at timestamptz NOT NULL,
  job_count int NOT NULL,
  complete boolean NOT NULL,
  run_id bigint REFERENCES runs(id),
  PRIMARY KEY (source_id, snapshot_date, origin)
);

CREATE TABLE quality_issues (
  id bigserial PRIMARY KEY,
  run_id bigint NOT NULL REFERENCES runs(id),
  source_id bigint REFERENCES sources(id),
  check_name text NOT NULL,
  severity text NOT NULL CHECK (severity IN ('info','warning','error')),
  affected int NOT NULL,
  detail jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX quality_once ON quality_issues (run_id, coalesce(source_id,0), check_name);

CREATE TABLE duplicate_pairs (
  job_a bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  job_b bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  rule text NOT NULL,
  scope text NOT NULL CHECK (scope IN ('within_source','cross_source')),
  score real NOT NULL,
  PRIMARY KEY (job_a, job_b), CHECK (job_a < job_b)
);

CREATE TABLE reposts (
  id bigserial PRIMARY KEY,
  source_id bigint NOT NULL REFERENCES sources(id),
  old_job_id bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  new_job_id bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE, -- equals old_job_id for a reopened job
  kind text NOT NULL CHECK (kind IN ('reopened','new_id_same_text')),
  gone_seen_on date NOT NULL,          -- date of the complete snapshot without the job
  back_seen_on date NOT NULL,
  evidence jsonb NOT NULL DEFAULT '{}',
  UNIQUE (old_job_id, new_job_id, kind, back_seen_on)
);

CREATE TABLE alerts (
  id bigserial PRIMARY KEY,
  job_id bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  profile text NOT NULL,
  score real NOT NULL,
  reasons jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (job_id, profile)
);

CREATE TABLE parser_attempts (
  id bigserial PRIMARY KEY,
  site text NOT NULL,
  source_id bigint REFERENCES sources(id),
  attempt int NOT NULL,
  agent text NOT NULL,                 -- which coding agent and model
  started_at timestamptz NOT NULL,
  finished_at timestamptz,
  status text NOT NULL,                -- accepted, rejected, error
  reason text,
  code_path text,
  train_result jsonb, holdout_result jsonb, reference_result jsonb,
  UNIQUE (site, attempt)
);
