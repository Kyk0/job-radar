-- The parser that is in use now, tested again on pages that its author (the agent) never had.
-- kind 'holdout': the saved pages held back when the parser was written.
-- kind 'live': job pages fetched later by the daily crawl, which are not among the saved pages at all.
CREATE TABLE parser_checks (
    site            text NOT NULL,
    kind            text NOT NULL CHECK (kind IN ('holdout', 'live')),
    source_id       bigint NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    checked_at      timestamptz NOT NULL DEFAULT now(),
    parser          text NOT NULL,
    parser_sha256   text,                 -- file in use now
    accepted_attempt int,
    accepted_sha256 text,                 -- file of the attempt that was accepted
    train_hashes    text[] NOT NULL,      -- every page given to the agent in any attempt for this site
    test_hashes     text[] NOT NULL,      -- pages used for this check
    left_out        int NOT NULL,         -- pages not used because hash, text or URL was also in training
    ok              boolean,              -- NULL: there was no page to test on
    result          jsonb,
    PRIMARY KEY (site, kind)
);
