-- One row per company whose own career page we looked for: what we found, or why it dropped out.
CREATE TABLE career_checks (
  company_id bigint PRIMARY KEY REFERENCES companies(id),
  site text UNIQUE,                    -- slug, used as parser name 'site:<slug>'
  outcome text NOT NULL,               -- candidate, robots, blocked, unreachable, no_career_link, platform, ...
  detail text,
  career_url text,
  listing_url text,
  platform text,                       -- hiring platform behind the page, if any
  needs_js boolean NOT NULL DEFAULT false,
  link_re text,                        -- URL pattern shared by the job pages of this site
  pages jsonb NOT NULL DEFAULT '[]',   -- saved pages: url, type, sha256, title
  sitemap_jobs jsonb NOT NULL DEFAULT '[]',
  requests int NOT NULL DEFAULT 0,
  checked_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX career_checks_outcome ON career_checks (outcome);
