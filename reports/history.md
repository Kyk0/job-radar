# History from web archives and reposts

Results of 27 December 2026, after the removal of personal data and a new parse of all stored pages. The full output is in
`reports/output/reposts.txt` and `reports/output/coverage_archive.txt`.

| Result | Value |
|---|--:|
| Archive pages loaded, none failed | 5,648 |
| Boards / jobs seen in them | 1,207 / 42,768 |
| Months with captures (November 2025 to December 2026) | 14 |
| Pages that could not be parsed | 39 |
| Boards with 3 or more full lists (the repost sample) | 1,036 |
| Jobs in the sample / of them seen to leave | 44,471 / 31,148 |
| Reposted jobs | 1,536 = 3.45 % of all, 4.93 % of those that left |
| Reopened under the same id, all platforms | 1,047 jobs, 2.35 % |
| New id with the same text, Recruitee only | 396 of 14,389 jobs |

Every result is the output of a saved query:

| Question | Command |
|---|---|
| Rebuild the tables | `python -m jobradar.archive.loader --finalize && python -m jobradar.pipeline.reposts` |
| What was loaded, months, parse errors | `deploy/psql.sh -f reports/coverage_archive.sql` |
| Reposts with sample size | `deploy/psql.sh -f reports/reposts.sql` |
| 30 repost pairs to read by hand | `deploy/psql.sh -x -f reports/repost_sample.sql` |
| The first test with 50 companies | `reports/coverage_pilot.md` |

## Where the history comes from

Only Common Crawl, 14 monthly crawls from CC-MAIN-2025-47 to CC-MAIN-2026-51. The Internet Archive is not used (see
SOURCES.md). Each page is one HTTP range request for one archived record, at most one per second. A snapshot keeps the
capture date of the archive and is marked `archive`; pages that we fetched ourselves are marked `live`.

**Which companies.** When the load started, 8,409 boards had a usable list page in at least 3 crawls. That is far more than
one request per second can load in an evening. Boards were taken in the order of a hash of their name, so size and
alphabet play no role, with fixed weights per platform (Greenhouse 5, Recruitee 5, Personio 2, Ashby 2, Teamtailor 1,
Lever 1) and up to 8 crawls each, spread over time. The load was stopped on the owner's request before its planned end.
It is a random sample inside each platform, but the mix of platforms is our choice: overall shares describe this sample,
not the job market.

**Not possible.** Archived Workable pages and single Ashby jobs are empty shells filled by JavaScript. Lever (US) has no
archived lists.

## When does a list count as complete?

Only when the page proves it: Greenhouse says page 1 of 1 and the total agrees; Personio's department counts or tabs
agree with the jobs shown; Teamtailor has no "show more" button; Recruitee, Ashby and Lever send the whole list at once.
Pages cut off by the archive, filtered pages, language versions (Personio, Teamtailor) and empty lists never prove that a job
was gone. If the first page of a board was not the full list, its other pages were not requested.

## How reposts are counted

The rules are in `src/jobradar/pipeline/reposts.py`, tested with simulated data in a separate test database only.

- **Reopened:** the same job id was seen, was missing from a later complete list, and was seen again after that.
- **New id, same text:** a job was missing from a complete list, and another id with the same title, place and text (equal,
  or at most 3 of 64 simhash bits different) started after the old one was last seen.
- Only boards with at least 3 complete list days count. If a board ever had two open jobs with the same title and place on
  one day, that title is left out, because it is several openings and not a repost.
- If one of the two texts is unknown, the pair is not counted. The report shows it as a separate, weaker sign.

## Is the number fair?

- **Reopened: yes, as a lower limit.** The rule needs only ids and works on all platforms. But there are weeks between two
  copies (query 8), and everything that closed and came back in between is invisible.
- **New id, same text: only for Recruitee**, because its archived pages carry the full text of every job. Greenhouse has
  the text only on older list pages, and the other platforms almost never. The share over all platforms is therefore too
  low; use the Recruitee row of query 3 and say that it is Recruitee only.
- Boards with long lists are missing (Greenhouse above 50 jobs, Teamtailor above 20).
- A repost with a new title, a new place or a rewritten text is not found.
- "Nearly the same text" can be a template: an agency may fill in another client, a chain another branch. The report shows
  these pairs on their own line. Even an equal text can be a second vacancy of the same kind; the pages cannot tell.
- The archived job pages that could settle many "text unknown" pairs were found in the index but not loaded.

## Check by hand (2026-12-26, before the personal data was removed)

- 30 random "new id, same text" pairs, titles, places and word-by-word text differences read by the agent that wrote the
  code: 24 texts were identical and 6 differed in a few words. 29 look like real reposts. One is doubtful: a restaurant chain, where
  the new text names a branch and the old one does not.
- 30 random "reopened" jobs, checked by script against the stored pages: in all 30 the id is on the page before and on
  the page after, and it is not on the complete page in between.
