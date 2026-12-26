-- Indexes for the search page. All are partial: the search shows open jobs only by default.
-- "No publish date" is stored as -infinity in the key, so one row comparison gives the next page.
CREATE INDEX jobs_open_posted ON jobs
  (coalesce(published_at, '-infinity'::timestamptz) DESC, id DESC) WHERE is_open;
CREATE INDEX jobs_open_country_posted ON jobs
  (country, coalesce(published_at, '-infinity'::timestamptz) DESC, id DESC) WHERE is_open;
-- Title-only text search. The weight in jobs.tsv is not kept by GIN, so asking it for title hits
-- would read every matching row's full tsvector from TOAST.
CREATE INDEX jobs_open_title_fts ON jobs USING gin (to_tsvector('simple', title)) WHERE is_open;
