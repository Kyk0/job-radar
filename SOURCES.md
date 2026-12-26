# Data sources: what we may use, and why

All links below were opened on **2026-12-25** unless a line says otherwise. Quotes are copied from those pages.
This is an engineering decision log, not legal advice.

**Use case judged:** a personal, non-commercial, local database for the owner's own job search and portfolio. One
collection per day, at most 1 request/s per host, honest user agent, no logins, no personal data kept, nothing republished.

## Summary

| # | Source | Decision | Our max rate | Basis |
|---|---|---|---|---|
| 1 | Greenhouse Job Board API | ALLOW | 1/s | documented no-auth GET, robots allows path |
| 2 | Lever Postings API | ALLOW | 1/s (Crawl-delay 1) | docs say jobs "may be scraped by third parties" |
| 3 | Ashby Job Postings API | ALLOW, with caveat | 1/s | documented no-auth endpoint; robots.txt is unreadable (401) |
| 4 | SmartRecruiters Posting API | **SKIP** | 0 | robots disallows; API policy prohibits harvesting |
| 5 | Recruitee Careers Site API | ALLOW | 1/s for all tenants together | documented; terms call the site public |
| 6 | Personio XML feed | ALLOW, with caveat | 1/s for all tenants together | documented, robots allows all; website terms not readable |
| 7 | Teamtailor `/jobs.rss` | ALLOW | 1/s for all tenants together | official feed guide, "publicly available" |
| 8 | Workable public accounts endpoint | ALLOW | 1/s | documented as "public endpoints" |
| 9a | Traffit public job feed | ALLOW | 1/s for all tenants together | "do not require authorization" |
| 9b | Breezy, Pinpoint, Homerun, JOIN, Rippling, BambooHR, JazzHR | **SKIP** | 0 | no official no-auth feed found, see section 9 |
| 10 | Common Crawl index and WARC data | ALLOW | index: 1 thread, 1 per 2 s; data: 1/s | robots.txt comments invite this use |
| 11 | Internet Archive Wayback Machine | **SKIP** | 0 | "scholarship and research purposes only"; blocking automated traffic |
| 12a | Wikidata SPARQL | ALLOW | 1 query at a time, 1 per 2 s | CC0, documented endpoint |
| 12b | Estonian Business Register open data | ALLOW | one file download per refresh | CC BY 4.0, contains websites |
| 12c | Latvian register open data | not needed | 0 | CC0, but no website found in what we read |
| 12d | Lithuanian open data portal | **SKIP** | 0 | the portal blocked our request |
| 13 | Individual company career sites | per-host check | 1/s, slower if asked | see policy at the end |

## How we decide

1. A login, key, CAPTCHA, block page or an explicit ban on our kind of use means SKIP.
2. robots.txt is obeyed by default.
3. robots.txt is written for crawlers that discover and index pages. If a robots.txt `Disallow` conflicts with the
   operator's **own documentation of that exact endpoint for programs**, the specific documentation can win, but only when
   the operator's terms do not prohibit our use. This exception is used twice: Common Crawl (its robots.txt says so itself)
   and Wikidata SPARQL. It is **not** applied to SmartRecruiters, whose policy points the same way as its robots.txt.
4. "Documented" usually means documented for the platform's *customers*, to build their own career page. Only Lever says
   outright that third parties may read the jobs. For the others, our use is an inference from an unauthenticated,
   documented, public endpoint plus the lack of any prohibition found. It is not express permission.
5. If a platform later blocks us, changes its terms or asks us to stop, we drop it.
6. A SKIP covers archived copies too: we do not load Common Crawl captures of a platform that we skip live.

## 1. Greenhouse Job Board API: ALLOW

- **Endpoint:** `GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true`
- **Read:** <https://boards-api.greenhouse.io/robots.txt>, <https://developers.greenhouse.io/job-board.html> (redirects to
  docs.greenhouse.io), <https://www.greenhouse.com/legal>
- **robots.txt:** `User-agent: *` / `Disallow: /embed/`. Our path is allowed.
- **Docs:** "Since we give you access to the raw data, you can build careers pages with a unique look and feel". "Only the
  application submission endpoint [...] requires Basic Auth."
- **Terms:** the legal page lists a customer Master Subscription Agreement and notices; no terms for API visitors were
  listed there. `/legal/terms-of-use` returned 404. The MSA itself was not read.
- **Rate:** "Requests may be rate limited for security and traffic reasons." No number given.
- **Implementation:** one response with all jobs, no pagination. `content` is HTML with escaped entities, so unescape it
  first. Live response has `first_published` and `updated_at`. Never fetch `/embed/`.

## 2. Lever Postings API: ALLOW

- **Endpoint:** `GET https://api.lever.co/v0/postings/{site}?mode=json` (EU instance: `https://api.eu.lever.co/v0/postings/{site}`)
- **Read:** <https://api.lever.co/robots.txt>, <https://github.com/lever/postings-api/blob/master/README.md> (raw file),
  <https://www.lever.co/legal/terms-of-service> (last updated August 25, 2023)
- **robots.txt:** `Allow: /`, `Crawl-delay: 1`. The EU host's robots.txt was not read, so the crawler must check it.
- **Docs:** "Note that all job postings in the `published` state are publicly viewable. These jobs may be scraped by third
  parties." This is the clearest permission of all sources.
- **Terms:** a customer agreement. A keyword search for scraping, crawling and robots found nothing.
- **Rate:** 1 s between requests (robots). The documented 429 limit concerns application POSTs, which we never send.
- **Implementation:** optional `skip` and `limit`. `createdAt` is epoch milliseconds. Text is split over `description`,
  `lists` and `additional`.

## 3. Ashby Job Postings API: ALLOW, with caveat

- **Endpoint:** `GET https://api.ashbyhq.com/posting-api/job-board/{org}?includeCompensation=true`
- **Read:** <https://api.ashbyhq.com/robots.txt>, <https://developers.ashbyhq.com/docs/public-job-posting-api>,
  <https://www.ashbyhq.com/resources/terms> (last updated September 29, 2025), <https://www.rfc-editor.org/rfc/rfc9309.txt>
- **robots.txt:** HTTP 401 "Unauthorized". It is not a disallow. RFC 9309 section 2.3.1.3 puts 400-499 under "unavailable":
  "the crawler MAY access any resources on the server". The API host seems to answer 401 on unknown paths, while the
  documented endpoint answers 200 without a key.
- **Docs:** "This API allows you to get data for all currently published Job Postings for your organization." The audience is
  the customer. The response has a field named `scrapeableCompensationSalarySummary`, which suggests reading by machines
  is expected.
- **Terms:** section 5.1 binds the Customer and bans, for example, access "in order to build a competitive product or
  service". We are not a customer and do not build an ATS. No scraping clause was found.
- **Rate:** none stated on the pages read.
- **Implementation:** no pagination. Responses can be large (57 jobs were 2.7 MB). Keep only `isListed: true`. Descriptions
  can contain recruiter names and LinkedIn links, so scrubbing matters here. Use only this path on this host.

## 4. SmartRecruiters Posting API: SKIP

- **Endpoint considered:** `https://api.smartrecruiters.com/v1/companies/{id}/postings`
- **Read:** <https://api.smartrecruiters.com/robots.txt>, <https://developers.smartrecruiters.com/docs/posting-api>,
  <https://developers.smartrecruiters.com/docs/endpoints>, <https://developers.smartrecruiters.com/docs/the-smartrecruiters-platform>,
  <https://developers.smartrecruiters.com/docs/throttling-policies>, <https://www.smartrecruiters.com/legal/terms-of-use/>,
  <https://help.sap.com/doc/sap-api-policy/latest/en-US/API_Policy_latest.pdf> (v.4.2026a)
- **robots.txt:** `User-agent: LinkedInBot` / `Allow: /v1/companies/`, then `User-agent: *` / `Disallow: /`.
- **Docs:** "SmartRecruiters Posting API allows our customers to build fully customizable career sites." They also say "any
  use of SmartRecruiters APIs is governed by the SAP API Policy".
- **API policy 2.2.2:** outside endorsed pathways "SAP prohibits API use for: [...] (b) scraping, harvesting, or systematic
  and/or large-scale data extraction or replication."
- **Reason:** robots.txt and policy agree, and the policy names what we would do. Not used live or from archives.

## 5. Recruitee (Tellent) Careers Site API: ALLOW

- **Endpoint:** `GET https://{company}.recruitee.com/api/offers/`
- **Read:** <https://tellent.recruitee.com/robots.txt>, <https://docs.recruitee.com/reference/intro-to-careers-site-api>,
  <https://docs.recruitee.com/reference/offers>, <https://recruitee.com/terms>
- **robots.txt (one tenant):** `User-Agent: *` / `Disallow: /v/`. Our path is allowed.
- **Docs:** "Returns a collection of published company jobs." The careers API "allows to view company's jobs [...] from
  candidate perspective".
- **Terms 2.9:** the Careers Site "is intended, among other things, to provide the public with a list of job opportunities,
  and therefore Subscriber's usage of the Careers Site is not intended to be private."
- **Rate:** none stated on the pages read.
- **Implementation:** no pagination documented. Filters: `department`, `tag`. An unknown tenant redirects to `recruitee.com`
  (HTML, status 200), so treat a redirect off the tenant host as dead. Our probe tenant had 0 offers, so the live job
  fields are **not** verified yet. Do not use the ATS API or the partner XML feed.

## 6. Personio XML feed: ALLOW, with caveat

- **Endpoint:** `GET https://{company}.jobs.personio.de/xml` (and `.com`)
- **Read:** `robots.txt` on personio.jobs.personio.de and .com, <https://developer.personio.de/docs/retrieving-open-job-positions>,
  <https://developer.personio.de/page/api-security-policy-and-api-use-policy>
- **Could not read:** <https://www.personio.com/terms-of-use/> returned 429 with a "Vercel Security Checkpoint". We did not
  try to get around it. The marketing site must not be fetched by the crawler.
- **robots.txt:** `User-agent: *` / `Allow: /` on both hosts.
- **Docs:** "Current open job postings can be retrieved in XML format under myaccount.jobs.personio.de/xml".
- **Policy:** written for integration partners with credentials; it bans use that "exceeds reasonable request volume".
- **Rate:** no number stated on the pages read.
- **Implementation:** no pagination. Root element `workzag-jobs`, items `position`. `jobDescriptions` can be empty (it was in
  the first item of our probe). If a tenant returns a checkpoint or 429, back off, then drop it.

## 7. Teamtailor career sites: ALLOW through the RSS feed

- **Endpoint:** `GET https://{company}.teamtailor.com/jobs.rss?per_page=100&offset=0`
- **Read:** <https://career.teamtailor.com/robots.txt>,
  <https://support.teamtailor.com/en/articles/11171756-rss-feed-how-to-guide> (November 2, 2026),
  <https://www.teamtailor.com/en/terms-and-conditions/> (May 2, 2026)
- **robots.txt:** disallows `/app/`, `/messages/`, `/messenger/`, `/facebook/tab/`, `/jobs/internal/`. Also
  `Content-Signal: search=yes, ai-train=no, ai-input=yes`, so this data must never be used to train a model.
- **Docs:** "With Teamtailor, we provide an RSS feed for your jobs page"; "all of the data is publicly available".
- **Terms:** a customer agreement. No scraping or crawling clause found by keyword search.
- **Rate:** none stated on the pages read.
- **Implementation:** default 100 jobs; page with `offset` and `per_page`. Description is escaped HTML; locations use the
  `tt:` namespace. The keyed API (`docs.teamtailor.com`) is not used.

## 8. Workable public accounts endpoint: ALLOW

- **Endpoint:** documented as `GET https://www.workable.com/api/accounts/{account}?details=true`. It redirects to
  `https://apply.workable.com/api/v1/widget/accounts/{account}?details=true`, so we call that address directly.
- **Read:** <https://apply.workable.com/robots.txt>, <https://www.workable.com/robots.txt>,
  <https://help.workable.com/hc/en-us/articles/115012771647-Using-the-Workable-API-to-create-a-careers-page>,
  <https://www.workable.com/terms>
- **robots.txt:** apply host has an empty `Disallow:` (everything allowed) and
  `Content-Signal: search=yes, ai-input=yes, ai-train=no`. www host disallows `/j/`, `/admin` and login paths.
- **Docs:** "to get the list of your published jobs only, you can try in your terminal the below public endpoints".
- **Terms:** customer terms. No clause on scraping or crawling found by keyword search.
- **Rate:** none stated for this endpoint on the pages read.
- **Implementation:** no pagination seen; `details=true` adds descriptions. An unknown account returned 404. Dates are days,
  not timestamps. Do not use `/spi/v3` (needs a token). Never train a model on this data.

## 9. Other platforms

**Added: Traffit (Poland and region).**

- **Endpoint:** `GET https://{company}.traffit.com/public/an/list/?limit=100&offset=0`
- **Read:** <https://api.traffit.com/>, <https://traffit.com/en/terms>, <https://traffit.traffit.com/robots.txt> (404, so no
  restriction is published)
- **Docs:** "Public API endpoints do not require authorization and are safe to call from a browser".
- **Implementation:** `limit` 1-100, `offset` must be a multiple of `limit`. If a tenant protects the feed and asks for a
  token, skip that tenant. No rate stated for this feed.
- **Response shape (from the docs; our probe tenant had 0 jobs):**
  `{"count": 12, "items": [{"advertPublishId": 21, "nrRef": "3/3/2026/TT/48", "recruitmentId": 48, "advertId": 24,
  "url": "https://.../public/an/<hash>?source=career_page", "validStart": 1774536128, "validEnd": null,
  "title": "Java Developer", "language": "en", ...}]}`

**Skipped:**

| Platform | What we found |
|---|---|
| Breezy | `{c}.breezy.hr/json` is not in the index of the official docs (developer.breezy.hr/llms.txt). robots.txt allows it, but breezy.hr/terms answered 403. |
| Pinpoint | The official API needs an `X-API-KEY`. `postings.json` is not in the official docs index; only third parties describe it. |
| Homerun | "All API endpoints require Bearer authentication." |
| JOIN | Public docs describe an API with an authentication section. No public feed seen; its auth page was not readable (404). |
| Rippling | No job board entry matched in the docs index. Only third-party scrapers describe a feed. |
| BambooHR, JazzHR | Official docs were **not** opened. No official public feed turned up in our searches. |

## 10. Common Crawl: ALLOW

- **Endpoints:** `https://index.commoncrawl.org/{crawl}-index?url=...&output=json`, `https://index.commoncrawl.org/collinfo.json`,
  and range requests on `https://data.commoncrawl.org/{warc path}`
- **Read:** both robots.txt files, <https://commoncrawl.org/terms-of-use> (last updated March 7, 2024),
  <https://commoncrawl.org/get-started>, <https://commoncrawl.org/faq>
- **The conflict, and why we allow it:** both robots.txt files disallow `*`, but their own comments remove the doubt:
  - index: "this file is for crawlers, and doesn't mean that you should not talk to the CDX API."
  - data: "this disallow is for crawlers. of course you are welcome to download our data via https."
  - get-started: "you can use any HTTP download agent, such as cURL or wget".
- **Etiquette (FAQ):** "Our CDX API endpoint is frequently abused and therefore heavily rate limited." "Please sleep between
  calls to our API [...], don't run multiple threads at once on the same IP, and don't use proxy networks." On 503 "please
  slow down your request rate"; if blocked, "please wait 24 hours before trying again." No number is given; ours is our choice.
- **Personal data (terms, section 2):** forbidden are "(b) invading other people's privacy" and "(l) collecting or harvesting
  any personally identifiable information or personal information for use separately from the Crawled Content". So names,
  emails and phones are scrubbed **before** anything is stored, and raw WARC records are not kept.
- **Third-party content:** Crawled Content "may be subject to separate terms of use or terms of service from the owners", and
  users must not violate "intellectual property rights". We keep job facts and scrubbed text locally, publish none of the
  text, and load only captures of sources that are ALLOW here.
- **Implementation:** one worker for the index. Broad searches should use the columnar URL Index files rather than many CDX
  calls. Newest crawl today: `CC-MAIN-2026-51`. A missing capture proves nothing: "Common Crawl's dataset is a sample of the
  web". Never alter a capture date.

## 11. Internet Archive Wayback Machine: SKIP

- **Endpoints considered:** `https://web.archive.org/cdx/search/cdx`, `https://web.archive.org/web/{ts}id_/{url}`
- **Read:** <https://web.archive.org/robots.txt> (404), <https://archive.org/robots.txt> (disallows only `/control/` and
  `/report/`), <https://github.com/internetarchive/wayback/tree/master/wayback-cdx-server> (raw README),
  <https://blog.archive.org/2026/09/15/an-update-on-wayback-machine-access/>, <https://archive.org/about/terms>
- **Terms:** the current page needs JavaScript and gave no text. We read a capture from 2023-06-01 (terms dated 31 Dec 2014):
  "Access to the Archive's Collections is provided at no cost to you and is granted for scholarship and research purposes
  only." Users also agree "(d) not to collect or store personal data about anyone". Today's wording is **unconfirmed**.
- **Current stance (September 15, 2026):** "The Internet Archive's Wayback Machine has been hit by waves of high-volume
  automated traffic, and we've put protections in place to keep the service running." Blocked requests get 429.
- **Rate:** the CDX README gives no request rate. We found only third-party figures and do not rely on them.
- **Reason:** a job search and portfolio is not clearly "scholarship and research", and bulk automated reads are what the
  Archive is defending against now. The owner may use it only "if its rules allow it", and we cannot show that they do.
  Common Crawl covers the history instead; its gaps are reported as gaps. Reconsider only with written permission.

## 12. Company lists for the Baltics, then Europe

**12a. Wikidata: ALLOW.**

- **Endpoint:** `https://query.wikidata.org/sparql?query=...&format=json`
- **Read:** <https://query.wikidata.org/robots.txt>, <https://www.mediawiki.org/wiki/Wikidata_Query_Service/User_Manual>,
  <https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/API>, <https://www.wikidata.org/wiki/Wikidata:Licensing>,
  <https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy>
- **Conflict:** robots.txt disallows `/sparql`, but the manual says "SPARQL queries can be submitted directly to the SPARQL
  endpoint with a GET or POST request to https://query.wikidata.org/sparql". A few documented queries are not indexing.
- **Licence:** "All structured data [...] is released into the public domain under Creative Commons Zero".
- **Limits:** 60 s per query; 60 s of processing time per 60 s per client; 5 parallel queries per IP; 429 when exceeded. The
  user agent must carry contact information or scripts "may be blocked without notice".
- **Implementation:** use P17 (country) and P856 (website). List classes explicitly: our query with a `P279*` subclass walk
  timed out, while direct classes answered. Entities with a website in four direct classes (business, enterprise, company,
  public company): Lithuania 326, Latvia 452, Estonia 397. The old endpoint "may start to degrade in February 2027" and is
  available until June 2027; the replacement is `https://query-next.wikidata.org/sparql`.

**12b. Estonian Business Register open data: ALLOW.**

- **File:** `https://avaandmed.ariregister.rik.ee/sites/default/files/avaandmed/ettevotja_rekvisiidid__yldandmed.json.zip`
- **Read:** <https://avaandmed.ariregister.rik.ee/en/downloading-open-data>,
  <https://avaandmed.ariregister.rik.ee/en/terms-service>
- **Licence:** the page's licence link points to CC BY 4.0. "Downloading open data requires acceptance of the license terms."
  Attribution needed in the README: Estonian Business Register (RIK), CC BY 4.0. Its robots.txt was not opened, so check it
  before the download.
- **Personal data:** the re-user must comply with the GDPR. The contacts list mixes emails, mobiles and websites. Read **only**
  entries with `"liik": "WWW"` and discard the rest while streaming; delete the zip after import.
- **Size of the benefit:** in the first 1.5 MB of the zip we counted 197 WWW entries against 2,542 emails, so few firms list a site.

**12c. Latvia:** the national portal API (data.gov.lv) marks the register datasets as `CC0-1.0`. We saw no website field in
what we read and did not open the data files, so this could supply names only. Not needed now.

**12d. Lithuania:** data.gov.lt answered our request with a "Web Page Blocked!" page, so it is dropped. A third-party site
says the register is CC BY 4.0; this is unconfirmed. Use Wikidata for Lithuania.

**Rest of Europe:** Wikidata, with the same query per country. No job boards at any step.

## 13. Policy for individual company career sites

A company site has no shared terms, so the crawler decides per host and records the evidence:

1. **Check robots.txt before any page**, with our own user agent, and again when the stored copy is older than 24 hours.
   Store in the database: host, URL, fetch time, HTTP status, body hash, matched rule, crawl delay, decision and reason.
2. **Read the status as RFC 9309 does:** 2xx: obey the rules. 4xx: no rules published, go on. 5xx or network error: treat as
   fully disallowed and try another day. **Stricter than the RFC:** 401, 403 or 429 on a company site means skip the host.
   Ashby's API host is the one named exception, because its endpoint is documented.
3. **Obey the most specific matching group**, `Disallow` and `Crawl-delay`. The rate is the slower of 1/s and the site's
   request. Tenants of one platform (`*.recruitee.com` and so on) count as one host.
4. **Fetch only** the career page, its job list and its job pages. Prefer JSON-LD `JobPosting`, which is published for machines.
   No login, application form, internal search flood or private API.
5. **Terms:** when a parser is written for a site, its author looks for terms of use and records link, date and result.
   An explicit ban on automated access means SKIP. No terms found is recorded as such, not as permission.
6. **Stop on resistance:** 403, CAPTCHA or a block page drops the host. 429 or 503: follow `Retry-After`; drop after repeats.
7. **Playwright** only renders pages that robots allows and that need JavaScript. Same user agent and rate, no stealth.
8. **If the career page redirects** to a platform, that platform's decision above applies. SKIP stays SKIP.
9. **Respect usage signals:** `ai-train=no` means no model training on that content.
10. **Remove** a company on request, and scrub names, emails and phones before storage.

## Limits of this review

- Terms were searched by keyword (scrape, crawl, robot, automated, harvest and similar) and read around the hits, not read in
  full by a lawyer.
- These probes used the user agent `JobRadar/0.1 (personal non-commercial job search project)`, without a contact link. The
  crawler must send the configured one, and that link must lead to a real page.
- Pages that failed to open are named in their sections. Nothing was quoted from a page that we could not open.
