# Parser agent: result and test on unseen pages

Measured on 26 December 2026. Every number comes from `reports/parser_agent.sql` (section in brackets).

## Result

- The agent (a command-line coding agent) was given **284 sites**. It produced an accepted parser for **220 (77.5 %)**
  in 416 recorded attempts [1]. 205 of the 220 passed at the first recorded attempt [4]. Reported cost: 72.64 USD [5].
- **64 sites were not accepted** [2]. For 47 the agent said that the saved pages hold no list of jobs. 17 failed the
  tests; the reasons are listed per site in the query.
- **184 agent-written parsers are active** today. The other 36 accepted sites [3]:

| Sites | Why the agent's parser is not in use |
|---:|---|
| 19 | A hosted hiring platform turned out to serve the page, so it is not an own career page |
| 10 | The generic schema.org parser passes the same test, so it is used and the site is not counted as agent-written |
| 3 | Trade job board, staffing agency, or an address that is a single advert |
| 2 | The terms of use ban automated access |
| 2 | Same list page as a sister company, used once |

Besides these, 39 active sources use the generic parser: 223 active career pages in total [6].

## Was each parser tested on pages it had not seen?

Yes, all 184. The file in use now was run again on the held-back pages of its site, and the hashes were compared.

| Check of the current file | Sources | Passed | Job pages right |
|---|---:|---:|---:|
| Held-back pages, agent parsers | 184 | 184 | 553 of 553 |
| Held-back pages, generic parser | 39 | 39 | 283 of 283 |
| Later pages from the crawl or a new visit, agent parsers | 106 | 106 | 742 of 744 |
| Later pages from the crawl or a new visit, generic parser | 27 | 27 | 146 of 146 |

- No page is in both sets for any site, by SHA-256 of the content [7]. Text and URL were compared too.
- Held-back job pages per agent parser [8]: one page for 26 parsers, two for 38, three for 29, four for 91.
- The other 78 agent parsers have no later page yet, so for them only the held-back pages count.
- Both misses on later pages are at norfa_lt (8 of 10 right).

## Limits of this proof

- Hashes were not stored during the first attempts. The split is a fixed function of the saved pages, so it was
  computed again. Its rule changed once; for sites with attempts under both rules, pages shown under either count as seen.
- The held-back pages decided acceptance, and a failed attempt told the agent the category of the failure (never the
  page). So they are unseen, but not a fully independent sample. The later pages are.
- Passing means at least 80 % of the job pages right for id, URL, title and text. Location, date and salary are not judged.
- 26 parsers rest on a single held-back page.

## Parsers changed after they were accepted

- 5 were repaired by the agent, not by hand, after a list page failed in the real crawl [10]: bnpparibas_ch, hse_ie,
  immanuelalbertinen_de, omrin_nl, stradini_lv. The failing page became a training page; the repaired files passed on
  the held-back pages. immanuelalbertinen_de, omrin_nl and stradini_lv have only one such page.
- 1 file was edited by hand: bluorbank_lv, a lambda turned into a function for the linter [9]. It passes again.
- The other 178 files are identical to the accepted attempt.

## What is missing from the attempts table

- Three attempts for humana_lt were deleted before the main run; they came from a trial with an unfair rule.
- Rules were corrected twice while the agent was running (harness 1 to 3), and sites that had failed got new attempts.
  Two parsers (olainfarm_lv, grindeks_com) were withdrawn and written again under the last rules.
- The parser for pst_lt was withdrawn: it followed adverts to a job board. Six pages were fetched there; the jobs were
  deleted and the pipeline now drops links to other sites.

## Playwright

- 1,026 sites that showed no jobs in plain HTML were opened with Playwright (`var/log/careerjs.log`).
- 41 showed a list of jobs. 7 of them are hosted platforms and 5 did not get an accepted parser.
- **29 active sources need Playwright**: 22 agent-written, 7 generic [12]. All 29 list pages were opened again with
  Playwright on 26 December and gave 1,319 jobs on their first pages.
- They were missing before because the work stopped after the search: 3 were registered late and 26 not at all.
- For 6 of them only a part of the jobs is listed (one category, country or place): kzcr_eu, kursana_de, gedia_de,
  playrix_com, posta_hu, skodagroup_com. They are marked as partial, so a missing job is never taken as closed.
