"""Rules a site parser must pass. All thresholds are here.

The reference is independent of the parser: it comes from JobPosting JSON-LD, or from the h1 / <title>
of the job page, plus the site's own sitemap and the job count shown on the page where they exist.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from selectolax.lexbor import LexborHTMLParser

from ..discovery.career_pages import TITLE_WORD
from ..parsers.jsonld import GENERIC_TEXT, _text, canonical_url, link_text, page_links, postings, same_site
from ..text import fold, html_to_text, norm_title

MIN_DETAIL_PASS = 0.8       # share of job pages where id, URL, title and text are all right
MIN_TITLE_SIMILARITY = 0.8  # parser title against the reference title of the same page
MIN_LISTING_RECALL = 0.7    # share of the job pages we opened that the parser lists
MAX_UNLISTED = 1             # ... but one unlisted page is accepted: the finder also saves odd pages
MIN_TITLE_MATCH = 0.8       # share of listed jobs whose listing title equals the job page title
MIN_DESCRIPTION = 200       # characters of plain text
MAX_SAME_TITLE = 0.5        # one title may not cover more than half of the list
MAX_NAV_SHARE = 0.0         # links that the home page has too and that are not job pages
MIN_HOLDOUT_DETAILS = 1
TIMEOUT = 90
RUNNER = Path(__file__).with_name("runner.py")

NAV_TITLE = re.compile(
    r"(home|about( us)?|contacts?( us)?|careers?|jobs?|news|blog|privacy( policy)?|cookies?|login|benefits|"
    r"open positions|vacanc(y|ies)|all jobs|next|previous|\d+|kontaktai|karjera|naujienos|apie mus|kontakti|"
    r"par mums|vakances|kontakt|karjäär|meist|karriere|über uns|datenschutz|impressum|english|lietuvių|"
    r"latviešu|eesti|deutsch|français)", re.I)
SITE_NAME = re.compile(r"\s+[|–—:·•»-]\s+")
# Pages that sit among the job pages but are certainly not jobs; they are left out of the reference.
NOT_A_JOB = re.compile(r"privatum|privacy|privat[ue]|cookie|slapuk|datenschutz|gdpr|terms|impressum", re.I)
COUNT = re.compile(
    r"\b(\d{1,4})\s+(?:open\s+)?(?:jobs|positions|vacancies|openings|results|stellenangebote|stellen|treffer|"
    r"offres|ofertas?|ofert|vacatures|lediga jobb|vakances|darbo pasiūlym\w+|pakkumist|stillinger)\b", re.I)


@dataclass
class SavedPage:
    path: str
    url: str
    type: str        # listing, page, detail
    token: str
    captured_at: str
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def body(self) -> bytes:
        return Path(self.path).read_bytes()


@dataclass
class Report:
    ok: bool
    messages: list[str]           # full text, only for pages the agent may see
    categories: list[str]         # safe to tell the agent about holdout pages
    numbers: dict[str, Any]


def run_parser(parser: Path, pages: list[SavedPage]) -> list[dict[str, Any]]:
    """Results in the order of the pages. A crash or a timeout is one error for all pages."""
    job = {"pages": [vars(p) for p in pages]}
    try:
        r = subprocess.run([sys.executable, "-I", str(RUNNER), str(parser)], input=json.dumps(job),
                           capture_output=True, text=True, timeout=TIMEOUT, env={"LANG": "C.UTF-8"}, check=False)
    except subprocess.TimeoutExpired:
        return [{"error": f"no answer within {TIMEOUT} s"}] * len(pages)
    if r.returncode != 0:
        tail = (r.stderr.strip().splitlines() or ["killed (time or memory limit)"])[-1]
        return [{"error": tail[:400]}] * len(pages)
    out: list[dict[str, Any]] = json.loads(r.stdout)
    return out


def similar(a: str, b: str) -> float:
    a, b = norm_title(a), norm_title(b)
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def reference_title(tree: LexborHTMLParser) -> tuple[str, list[str]]:
    """(kind, accepted titles) of a job page, without using the parser."""
    found = [t for t in (_text(p.get("title") or p.get("name")) for p in postings(tree)) if t]
    if found:
        return "jsonld", found
    texts = [" ".join(n.text(separator=" ").split()) for n in tree.css("h1")]
    texts = [t for t in texts if t and not NAV_TITLE.fullmatch(t)]
    kind = "h1" if texts else "title"
    if not texts:  # no h1 at all: any of the first headings may hold the title
        texts = [" ".join(n.text(separator=" ").split()) for n in tree.css("h2,h3")[:8]]
        kind = "h2/h3" if any(texts) else "title"
    metas = [n.attributes.get("content") or "" for n in tree.css('meta[property="og:title"]')]
    node = tree.css_first("title")
    for t in [*metas, node.text() if node else ""]:
        parts = SITE_NAME.split(" ".join(t.split()))
        texts += [t, parts[0], parts[-1], " - ".join(parts[:-1])]
    return kind, [t for t in dict.fromkeys(texts) if t]


def title_agrees(title: str, accepted: list[str]) -> bool:
    if any(similar(title, t) >= MIN_TITLE_SIMILARITY for t in accepted):
        return True
    # "Accountant" on a page headed "We are looking for: Accountant (Vilnius)".
    mine = norm_title(title)
    return len(mine) >= 8 and any(f" {mine} " in f" {norm_title(t)} " for t in accepted)


def _parent(url: str) -> str:
    return url.rstrip("/").rpartition("/")[0]


def looks_like_job(url: str, body: bytes) -> bool:
    """Used only for opened pages that the parser does not list: the finder also saves odd pages, and
    leaving those out is right. JobPosting data or a word such as 'engineer' in the heading decides."""
    if NOT_A_JOB.search(urlsplit(url).path):
        return False
    kind, titles = reference_title(LexborHTMLParser(body))
    return kind == "jsonld" or any(TITLE_WORD.search(fold(t)) for t in titles)


def _item_errors(j: dict[str, Any], page_url: str) -> str | None:
    title, url, ident = j.get("title"), j.get("url"), j.get("external_id")
    if not isinstance(ident, str) or not ident.strip() or len(ident) > 300:
        return "external_id must be a non-empty string"
    if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc:
        return f"url is not absolute: {url!r}"
    if not same_site(url, page_url):
        return f"url is on another site: {url}"
    if not isinstance(title, str) or not 3 <= len(title.strip()) <= 250:
        return f"bad title: {title!r}"
    if "<" in title or "\n" in title.strip():
        return f"title holds markup or line breaks: {title!r}"
    if NAV_TITLE.fullmatch(title.strip()) or GENERIC_TEXT.fullmatch(title):
        return f"title looks like a menu item or a button: {title!r}"
    return None


def evaluate(
    parser: Path, pages: list[SavedPage], scored: set[str], nav: set[str], sitemap: list[str],
) -> Report:
    """Run the parser on `pages`; pass or fail on the ones whose URL is in `scored`."""
    results = run_parser(parser, pages)
    later = [SavedPage(p.path, p.url, p.type, p.token, "2027-06-01T00:00:00+00:00", p.meta) for p in pages]
    again = run_parser(parser, later)
    msgs: list[str] = []
    cats: list[str] = []

    def fail(category: str, message: str) -> None:
        cats.append(category)
        msgs.append(f"[{category}] {message}")

    asked_for = {canonical_url(str(u)) for r in results for u, _ in r.get("next_urls", [])}
    listed: dict[str, dict[str, Any]] = {}  # canonical job URL -> item from a listing
    opened = {canonical_url(p.url) for p in pages if p.type == "detail"}
    n_listed = 0
    repeated = ""
    finder: dict[str, str] = {}  # link texts as the page finder reads them, without the parser
    count_seen: list[bool] = []
    for p, r, r2 in zip(pages, results, again, strict=True):
        if p.type == "detail":
            continue
        name = Path(p.path).name
        mine = p.url in scored
        for u, node in page_links(LexborHTMLParser(p.body), p.url):
            finder[u] = finder.get(u) or link_text(node)
        # A page that broke the parser in the real crawl. It is fine if it holds no jobs, or if the
        # parser no longer asks for it.
        repair = p.meta.get("repair")
        if "error" in r:
            if mine and not (repair and p.url not in asked_for):
                fail("exception", f"{name}: {r['error']}")
            continue
        jobs = r["jobs"]
        if repair and not jobs:
            continue
        n_listed += len(jobs)
        for j in jobs:
            if isinstance(j.get("url"), str):
                listed.setdefault(canonical_url(j["url"]), j)
        if not mine:
            continue
        if not jobs:
            fail("no_jobs", f"{name}: no jobs found")
            continue
        errors = [e for e in (_item_errors(j, p.url) for j in jobs) if e]
        if errors:
            fail("bad_items", f"{name}: {len(errors)} of {len(jobs)} items are invalid, e.g. {errors[0]}")
        ids = [j.get("external_id") for j in jobs]
        if len(set(ids)) < len(ids):
            fail("duplicate_ids", f"{name}: {len(ids) - len(set(ids))} repeated external_id values")
        titles = [norm_title(j.get("title") or "") for j in jobs]
        if len(titles) >= 4 and max(titles.count(t) for t in set(titles)) / len(titles) > MAX_SAME_TITLE:
            repeated = f"{name}: most items have the same title {titles[0]!r}"
        menu = [j["url"] for j in jobs if canonical_url(str(j.get("url"))) in nav
                and _parent(canonical_url(str(j.get("url")))) not in {_parent(u) for u in opened}]
        if len(menu) / len(jobs) > MAX_NAV_SHARE:
            fail("navigation", f"{name}: {len(menu)} items are links of the site menu, e.g. {menu[0]}")
        if "error" in r2 or [j.get("external_id") for j in r2["jobs"]] != ids:
            fail("unstable_ids", f"{name}: ids change when the same page is parsed on another day")
        wanted = {canonical_url(str(j["url"])) for j in jobs}
        asked = {canonical_url(str(u)) for u, t in r["next_urls"] if t == "detail"}
        if len(wanted & asked) < len(wanted):
            fail("next_urls", f"{name}: next_urls must hold (job.url, 'detail') for every job; "
                 f"{len(wanted - asked)} are missing")
        others = [p2.url for p2 in pages if p2.type == "page" and not p2.meta.get("repair")]
        if p.type == "listing" and others and not any(t == "page" for _, t in r["next_urls"]):
            fail("pagination", f"{name}: the list has more pages, e.g. {others[0]}; "
                 "return their URLs in next_urls as (url, 'page')")
        text = " ".join((LexborHTMLParser(p.body).body or LexborHTMLParser("<p></p>")).text(separator=" ").split())
        numbers = {int(m) for m in COUNT.findall(text)}
        if numbers:
            count_seen.append(len(jobs) in numbers or (len(sitemap) in numbers))

    details = [(p, r) for p, r in zip(pages, results, strict=True)
               if p.type == "detail" and (canonical_url(p.url) in listed or looks_like_job(p.url, p.body))]
    reachable = [canonical_url(p.url) in listed for p, _ in details]
    recall = sum(reachable) / len(details) if details else 0.0
    if listed and recall < MIN_LISTING_RECALL and len(details) - sum(reachable) > MAX_UNLISTED:
        missing = [p.url for (p, _), ok in zip(details, reachable, strict=True) if not ok and p.url in scored]
        fail("listing_recall", f"the listing pages give {sum(reachable)} of {len(details)} known job pages; "
             f"compare job.url with the job page URLs. Missing: {missing[:3]}")
    good = checked = title_ok = title_n = images = 0
    # Lines that only one job page has are the job; lines on several pages are the frame of the site.
    page_lines = {p.url: set(html_to_text(p.body.decode("utf-8", "replace")).split("\n")) for p, _ in details}
    shared = Counter(line for lines in page_lines.values() for line in lines)
    kinds: dict[str, int] = {}
    texts: dict[str, str] = {}  # listing title -> description
    for p, r in details:
        if p.url not in scored:
            continue
        item = listed.get(canonical_url(p.url))
        if item is None:
            continue  # counted by recall; it may be a page that is not a job
        checked += 1
        name = Path(p.path).name
        kind, accepted = reference_title(LexborHTMLParser(p.body))
        lines = page_lines[p.url]
        seen = finder.get(canonical_url(p.url), "")
        if kind != "jsonld" and seen and not any(title_agrees(seen, [t]) for t in accepted) and any(
                similar(seen, line) >= MIN_TITLE_SIMILARITY for line in lines):
            # No heading holds the title, but the link text of the list is a line of the job page.
            kind, accepted = "link text", [seen]
        kinds[kind] = kinds.get(kind, 0) + 1
        own_text = "\n".join(line for line in lines if shared[line] == 1)
        bad = _detail_errors(r, item, accepted, image_ad=len(own_text) < MIN_DESCRIPTION)
        images += len(own_text) < MIN_DESCRIPTION
        for category, message in bad:
            fail(category, f"{name}: {message}")
        good += not bad
        if not bad:
            texts[str(item.get("title"))] = html_to_text(r["jobs"][0].get("description_html"))
        title_n += 1
        title_ok += title_agrees(str(item.get("title")), [*accepted, *(str(j.get("title")) for j in r.get("jobs", []))])
    if repeated and title_ok < title_n:
        fail("same_title", repeated)
    if len(texts) >= 2 and any(texts.values()) and len(set(texts.values())) == 1:
        fail("same_text", "every job page gives the same description; return the text of the job itself")
    share = good / checked if checked else 0.0
    if checked < MIN_HOLDOUT_DETAILS:
        fail("no_detail", "no job page could be matched with a listed job")
    if title_n and title_ok / title_n < MIN_TITLE_MATCH:
        fail("listing_title", f"only {title_ok} of {title_n} titles in the list match the job page title")
    in_sitemap = {canonical_url(u) for u in sitemap}
    hits = sum(u in in_sitemap for u in listed)
    numbers_out = {
        "listed": n_listed, "listing_recall": round(recall, 3), "details_checked": checked,
        "details_ok": good, "detail_share": round(share, 3), "listing_titles_ok": title_ok, "ads_without_text": images,
        "reference": max(kinds, key=lambda k: kinds[k]) if kinds else None, "reference_pages": kinds,
        "sitemap_urls": len(in_sitemap), "listed_in_sitemap": hits if in_sitemap else None,
        "page_count_agrees": any(count_seen) if count_seen else None, "categories": sorted(set(cats)),
    }
    per_page = {"detail_exception", "detail_count", "detail_id", "detail_url", "detail_title", "detail_text"}
    hard = [c for c in cats if c not in per_page]
    return Report(not hard and share >= MIN_DETAIL_PASS, msgs, sorted(set(cats)), numbers_out)


def _detail_errors(
    r: dict[str, Any], item: dict[str, Any], accepted: list[str], image_ad: bool,
) -> list[tuple[str, str]]:
    """image_ad: the page itself has almost no text of its own, so an empty description is correct."""
    if "error" in r:
        return [("detail_exception", r["error"])]
    if len(r["jobs"]) != 1:
        return [("detail_count", f"a job page must give exactly 1 job, got {len(r['jobs'])}")]
    j = r["jobs"][0]
    out = []
    if j.get("external_id") != item.get("external_id"):
        out.append(("detail_id", f"external_id {j.get('external_id')!r} differs from {item.get('external_id')!r} "
                    "in the listing"))
    if j.get("url") != item.get("url"):
        out.append(("detail_url", f"url {j.get('url')!r} differs from {item.get('url')!r} in the listing"))
    if not title_agrees(str(j.get("title") or ""), accepted):
        out.append(("detail_title", f"title {j.get('title')!r} does not agree with the page heading"))
    text = html_to_text(j.get("description_html"))
    if len(text) < MIN_DESCRIPTION and not image_ad:
        out.append(("detail_text", f"description has {len(text)} characters, expected at least {MIN_DESCRIPTION}"))
    return out


def home_links(body: bytes, url: str) -> set[str]:
    return {u for u, _ in page_links(LexborHTMLParser(body), url)}
