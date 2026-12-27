"""Find the career page of each company and save a few of its pages, so parsers can be written offline.

Run with `python -m jobradar.discovery.career_pages [--limit N] [--countries LT LV EE]`.

Per site: home page -> career link -> (one more step to "open positions") -> pagination and up to 8 job
pages. Every request obeys robots.txt and the shared per-host time slots, is logged in `requests` under
a run of kind 'validate', and its body is kept in rawstore. The result is one row in `career_checks`.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from statistics import median
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

import asyncpg
import httpx
from selectolax.lexbor import LexborHTMLParser

from .. import db, rawstore
from ..config import settings
from ..crawler.browser import Browser
from ..crawler.robots import Robots, RobotsUnreachable
from ..parsers.jsonld import (
    GENERIC_TEXT,
    canonical_url,
    link_text,
    page_links,
    pagination,
    postings,
    site_key,
)
from ..parsers.registry import PLATFORMS
from ..pipeline.runs import finish_run, get_run
from ..text import fold
from .candidates import parse_url

log = logging.getLogger("jobradar.career")

MAX_BODY = 6_000_000
MAX_DETAILS = 8
MIN_JOBS = 3          # fewer jobs cannot be split into train and holdout pages
MAX_REQUESTS = 24     # per site, everything included

# Folded (no accents, lower case) words that lead to a career page.
CAREER = re.compile(
    r"\b(careers?|jobs?|vacanc(?:y|ies)|join (?:us|our team)|work (?:with|for|at) us|we.?re hiring|open positions|"
    r"karjer\w*|darbo (?:pasiul\w+|skelbim\w+|viet\w+)|laisv\w+ (?:darbo )?viet\w+|dirbk\w*|prisijunk\w*|"
    r"karjera|vakanc\w*|vakances|darbs pie mums|pievienojies\w*|darba piedavajum\w*|strada pie mums|"
    r"karjaar\w*|toopakkumi\w*|vabad (?:too|amet)koha\w*|tule toole|toole meile|liitu meiega|"
    r"karriere\w*|stellenangebote|offene stellen|jobangebote|arbeiten bei|carrieres?|nous rejoindre|"
    r"recrutement|rejoignez\w*|offres d.emploi|emplois?|kariera|praca|oferty pracy|empleo|trabaja con nosotros|"
    r"unete\w*|carreiras?|recrutamento|trabalhe connosco|lavora con noi|carriere|posizioni aperte|vacatures?|"
    r"werken bij|werkenbij|karriar\w*|lediga (?:jobb|tjanster)|jobba (?:hos|pa)|jobbe hos|ledige stillinger|"
    r"stillinger|job og karriere|rekrytointi|toihin|avoimet tyopaikat|tyopaikat|ura|kariéra|volna mista|"
    r"allas\w*|karrier|cariere|locuri de munca|zaposlitev|zaposlenje|prosta delovna mesta|storf)\b")
# Words for the list itself, one step below the career page.
LISTING = re.compile(
    r"\b((?:our|all|search|find|latest|current|view) jobs?|find your (?:next |new )?(?:job|role|career)|job ?(?:portal|board|market)|"
    r"(?:karriere|stellen|job)portal\w*|zu den (?:jobs|stellen\w*)|(?:alle|aktuelle|unsere) (?:jobs|stellen\w*)|"
    r"voln\w+ (?:pozici\w*|pracovn\w+)|nabidka prace|ledige jobber|apply now|empleos|offres|nos postes|oferty|"
    r"open vacancies|vacature ?overzicht|alle vacatures|jobs|open(?:ings| positions| roles| jobs| vacancies)|all (?:jobs|vacancies|positions)|vacanc(?:y|ies)|"
    r"(?:search|see|view|find|browse|explore) (?:all )?(?:our |open )?(?:jobs?|roles|positions|vacancies|opportunities)|"
    r"job (?:search|offers|openings|opportunities|listings?)|current (?:jobs|vacancies|opportunities)|"
    r"laisv\w+ (?:darbo )?(?:viet\w+|pozicij\w+)|darbo (?:pasiul\w+|skelbim\w+)|atviros pozicijos|skelbimai|vakanc\w*|"
    r"aktualas vakances|brivas darba vietas|vabad (?:too|amet)koha\w*|toopakkumi\w*|avatud (?:positsioon|konkur)\w*|"
    r"stellenangebote|offene stellen|stellenmarkt|jobborse|stellenborse|stellensuche|jobsuche|jobangebote|"
    r"offres d.emploi|nos offres|toutes (?:nos|les) offres|oferty pracy|aktualne oferty|ofertas\w*|vacantes|"
    r"posizioni aperte|offerte di lavoro|vacatures?|lediga (?:jobb|tjanster)|ledige (?:stillinger|jobs?)|"
    r"avoimet tyopaikat|volna mista|volne pozice|allasajanlat\w*|posturi|prosta delovna mesta)\b")
JOB_PATH = re.compile(
    r"job|vacan|vakan|karjer|karjaar|career|carrier|carreir|cariere|karier|position|opening|stelle|toopakk|tookoh|"
    r"offre|emploi|ofert|praca|emple|trabaj|lavor|vacature|jobb|ledig|tyopaik|rekry|recruit|recrut|stilling|"
    r"pozicij|skelbim|darb|konkurs|allas|posting|requisition|opportunit|rolle|roles", re.I)
NOT_JOB_PATH = re.compile(
    r"news|naujien|blog|press|uudis|aktual|jaunum|product|produkt|shop|event|story|stories|article|media|"
    r"cookie|privacy|privat|faq|contact|kontakt|login|policy|category|kategor|/tag|author|benefit|student|"
    r"culture|people|team|about|investor|\.(?:pdf|docx?|jpe?g|png|zip|xml|ics)$", re.I)
TITLE_WORD = re.compile(
    r"\b(\w*(?:manager|engineer|ingenieur|specialist|entwickler|leiter|techni[ck]\w*|inzinier\w*|mechani\w*|operator\w*)|"
    r"developer|analyst|assistant|director|consultant|head of|lead|intern|trainee|senior|junior|driver|sales|"
    r"vadybinink\w*|vadov\w*|darbuotoj\w*|specialist\w*|vairuotoj\w*|pardavej\w*|konsultant\w*|vyr\w*|"
    r"vaditaj\w*|darbiniek\w*|pardevej\w*|inzenier\w*|soferis|juht|spetsialist\w*|muuja|inseneri?|assistent\w*|"
    r"kaufmann|kauffrau|mitarbeiter\w*|sachbearbeiter\w*|fachkraft|werkstudent\w*|praktik\w*|charge\w*|responsable|"
    r"stage|alternance|kierownik|pracownik|tecnico|medewerker|monteur|saljare|medarbetare|selger|asiantuntija)\b"
    r"|\(?[mwfhx] ?/ ?[mwfdx]", re.I)

# Hiring platforms that we do not collect: found in links, frames or assets of a page.
OTHER_PLATFORMS = {name: re.compile(p, re.I) for name, p in {
    "smartrecruiters": r"smartrecruiters\.com", "workday": r"myworkday(?:jobs|site)?\.com",
    "successfactors": r"successfactors\.(?:com|eu)|jobs2web|rmkcdn|sapsf\.",
    "oracle": r"oraclecloud\.com|taleo\.net", "icims": r"icims\.com", "avature": r"avature\.net|avacdn\.net",
    "phenom": r"phenompeople|phenom\.com", "eightfold": r"eightfold\.ai", "cornerstone": r"csod\.com",
    "breezy": r"breezy\.hr", "bamboohr": r"bamboohr\.com", "jobvite": r"jobvite\.com",
    "softgarden": r"softgarden\.(?:io|de)", "dvinci": r"dvinci-(?:easy|hr)\.com|d\.vinci",
    "rexx": r"rexx-(?:systems|recruitment)", "umantis": r"umantis\.com", "onlyfy": r"onlyfy\.|prescreen\.io|prescreenapp",
    "concludis": r"concludis\.de", "talention": r"talention\.com", "join": r"join\.com/companies",
    "beesite": r"beesite\.de|milchundzucker", "erecruiter": r"erecruiter\.pl", "traffit": r"traffit\.com",
    "varbi": r"varbi\.com", "reachmee": r"reachmee\.com", "easycruit": r"easycruit\.com",
    "webcruiter": r"webcruiter\.(?:no|com)", "hrmanager": r"hr-manager\.net|talentech|recman\.",
    "emply": r"emply\.(?:com|net)", "laura": r"laura\.fi|rekrytointi\.com", "talentadore": r"talentadore\.com",
    "talentsoft": r"talent-?soft\.com|cegid\.cloud|accueil\.aspx\?LCID=", "digitalrecruiters": r"digitalrecruiters\.com",
    "flatchr": r"flatchr\.io", "inrecruiting": r"inrecruiting\.com|intervieweb\.it|altamirahrm|allibo",
    "zoho": r"zohorecruit\.", "pinpoint": r"pinpointhq\.com", "homerun": r"homerun\.co", "jobylon": r"jobylon\.com",
    "attrax": r"attrax\.co", "tribepad": r"tribepad", "eploy": r"eploy\.", "bullhorn": r"bullhorn",
    "jobtoolz": r"jobtoolz\.com", "cvwarehouse": r"cvwarehouse\.com", "teamio": r"teamio\.com|jobs\.cz|lmc\.eu",
    "radancy": r"tmpwebeng|radancy|talentbrew", "beamery": r"beamery\.com", "comeet": r"comeet\.co",
    "recruitee (own domain)": r"recruiteecdn\.com", "talentsconnect": r"my-job-shop\.com",
    "viterbit": r"viterbit\.com", "lumesse": r"lumessetalentlink\.com|recruitmentplatform\.com",
    "b-ite": r"b-ite\.com", "onecruiter": r"onecruiter\.com", "mainder": r"mainder\.ai",
    "helixjobs": r"helixjobs\.com", "datacruit": r"datacruit\.com", "talos": r"talosats-careers\.com",
    "jobtrain": r"jobtrain\.co\.uk", "dayforce": r"dayforcehcm\.com", "paylocity": r"paylocity\.com",
    "hellowork": r"magnet\.work|recruteur\.hellowork\.com", "reach-ats": r"reach-ats\.com", "dream.jobs": r"dream\.jobs",
    "werecruit": r"werecruit\.io", "rippling": r"rippling\.com", "ukg": r"ultipro\.com|ukg\.net", "hirehive": r"hirehive\.com",
    "50skills": r"50skills\.com", "alfred": r"alfred\.is", "nexxt": r"hrpuls|hr4you|hansalog|pi-asp\.de",
    "teamdash": r"teamdash\.com", "haileyhr": r"haileyhr", "jobadder": r"jobadder", "factorial": r"factorialhr\.",
    "job board": r"cvonline\.(?:lt|lv|ee)|(?<![\w-])cv\.(?:lt|lv|ee)\b|cvmarket\.|cvkeskus\.|cvbankas\.lt|darboskelbimai|"
                 r"tootukassa\.ee|linkedin\.com/(?:company/[^\"'/]+/)?jobs|pracuj\.pl|stepstone\.|duunitori|"
                 r"visidarbi\.lv|ss\.(?:com|lv)/|infojobs\.|jobindex\.dk|finn\.no|arbeidsplassen|profession\.hu",
}.items()}
TEAMTAILOR_OWN_DOMAIN = re.compile(r"teamtailor-cdn\.com|assets-aws\.teamtailor", re.I)


@dataclass
class Page:
    url: str
    final_url: str
    status: int | None
    body: bytes = b""
    sha: str = ""
    error: str = ""
    js: bool = False
    kind: str = ""
    hosts: list[str] = field(default_factory=list)  # hosts contacted while rendering

    @property
    def ok(self) -> bool:
        return self.status == 200 and bool(self.body)

    @property
    def tree(self) -> LexborHTMLParser:
        return LexborHTMLParser(self.body)


class SiteClient:
    """GET with robots.txt, shared host slots, a log in the database and bodies in rawstore."""

    def __init__(self, pool: asyncpg.Pool, run_id: int, browser: Browser | None = None) -> None:
        self.pool, self.run_id, self.browser = pool, run_id, browser
        self.http = httpx.AsyncClient(
            headers={"User-Agent": settings.user_agent, "Accept": "text/html,application/xhtml+xml,*/*;q=0.5"},
            timeout=httpx.Timeout(25, connect=12, pool=120), follow_redirects=False,
            limits=httpx.Limits(max_connections=150, max_keepalive_connections=50))
        self.robots = Robots(pool, self.http)

    async def slot(self, key: str) -> None:
        wait = await self.pool.fetchval(
            """INSERT INTO host_state AS h (host_key, interval_s, next_slot)
               VALUES ($1, 1.0, clock_timestamp() + interval '1 second')
               ON CONFLICT (host_key) DO UPDATE SET next_slot =
                 greatest(h.next_slot, clock_timestamp(), coalesce(h.blocked_until, '-infinity'))
                 + make_interval(secs => h.interval_s)
               RETURNING extract(epoch FROM
                 next_slot - make_interval(secs => interval_s) - clock_timestamp())::float8""", key)
        if wait and wait > 0:
            await asyncio.sleep(wait)

    async def permitted(self, url: str) -> str | None:
        """None if we may fetch the URL, otherwise the reason. Stricter than RFC 9309 (SOURCES.md, 13)."""
        parts = urlsplit(url)
        key = site_key(parts.hostname or "")
        try:
            allowed = await self.robots.allowed(url, lambda: self.slot(key))
        except RobotsUnreachable:
            return "unreachable"
        status = await self.pool.fetchval(
            "SELECT http_status FROM robots WHERE host=$1", f"{parts.scheme}://{parts.netloc}")
        if status in (401, 403, 429, 451):
            return "blocked"
        if status is None or status >= 500:
            return "unreachable"
        if not allowed:
            return "robots"
        delay = await self.robots.crawl_delay(url)
        if delay and delay > 1:
            if delay > 30:
                return "robots"  # a site that wants a request every minute does not want us
            await self.pool.execute(
                "INSERT INTO host_state(host_key, interval_s) VALUES ($1,$2::float8) ON CONFLICT (host_key) "
                "DO UPDATE SET interval_s=greatest(host_state.interval_s, $2::float8)", key, delay)
        return None

    async def get(self, url: str, purpose: str, js: bool = False) -> Page:
        """Fetch once per run: a second call for the same URL reads the saved copy."""
        row = await self.pool.fetchrow(
            "SELECT http_status, meta, error FROM requests WHERE run_id=$1 AND url_hash=md5($2) "
            "AND status<>'pending'", self.run_id, url + ("#js" if js else ""))
        if row:
            m = row["meta"]
            body = await asyncio.to_thread(rawstore.load, m["sha"]) if m.get("sha") else b""
            return Page(url, m.get("final_url", url), row["http_status"], body, m.get("sha", ""),
                        row["error"] or "", js, hosts=m.get("hosts", []))
        current, tries = url, 0
        for _ in range(8):
            reason = await self.permitted(current)
            if reason:
                return await self._save(Page(url, current, None, error=reason, js=js), purpose, 0, tries)
            await self.slot(site_key(urlsplit(current).hostname or ""))
            t0 = time.monotonic()
            page = await (self._render(url, current) if js else self._http(url, current))
            elapsed = int((time.monotonic() - t0) * 1000)
            tries += 1
            if page.status in (301, 302, 303, 307, 308) and page.final_url != current:
                current = page.final_url
                continue
            if (page.status is None or page.status in (429, 500, 502, 503, 504)) and tries < 2 and not js:
                await asyncio.sleep(5 if page.status != 429 else 30)
                continue
            return await self._save(page, purpose, elapsed, tries)
        return await self._save(Page(url, current, None, error="too many redirects", js=js), purpose, 0, tries)

    async def _http(self, url: str, current: str) -> Page:
        try:
            async with self.http.stream("GET", current) as r:
                if r.is_redirect and r.headers.get("location"):
                    return Page(url, urljoin(current, r.headers["location"]), r.status_code)
                chunks, size = [], 0
                async for chunk in r.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_BODY:
                        raise ValueError("body too large")
                    chunks.append(chunk)
                return Page(url, current, r.status_code, b"".join(chunks),
                            error="" if r.status_code == 200 else f"HTTP {r.status_code}")
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, UnicodeError) as e:
            return Page(url, current, None, error=f"{type(e).__name__}: {e}"[:200])

    async def _render(self, url: str, current: str) -> Page:
        assert self.browser
        try:
            r = await self.browser.render(current, self._xhr_ok)
        except Exception as e:  # noqa: BLE001 - browser errors have many types; the site is just skipped
            return Page(url, current, None, error=f"browser: {e}"[:200], js=True)
        return Page(url, r.url, r.status, r.body, error="" if r.status == 200 else f"HTTP {r.status}",
                    js=True, hosts=r.hosts)

    async def _xhr_ok(self, url: str) -> bool:
        return await self.robots.allowed(url)

    async def _save(self, p: Page, purpose: str, elapsed: int, tries: int) -> Page:
        if p.ok:
            try:
                p.sha = await rawstore.save_async(p.body)
            except rawstore.NotText as e:
                p.body, p.error = b"", str(e)
        meta: dict[str, Any] = {"sha": p.sha, "final_url": p.final_url}
        if p.js:
            meta |= {"js": True, "hosts": p.hosts}
        status = "done" if p.ok else "skipped" if p.error in ("robots", "blocked") else "failed"
        async with self.pool.acquire() as c, c.transaction():
            rid = await c.fetchval(
                "INSERT INTO requests(run_id, host_key, url, purpose, meta, status, attempts, http_status, "
                "error, finished_at) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,now()) ON CONFLICT DO NOTHING RETURNING id",
                self.run_id, site_key(urlsplit(p.url).hostname or ""), p.url + ("#js" if p.js else ""),
                "career_" + purpose, meta, status, tries, p.status, p.error or None)
            if rid and tries:
                await c.execute(
                    "INSERT INTO request_attempts(request_id, attempt, started_at, elapsed_ms, http_status, bytes, "
                    "error) VALUES ($1,$2,$3,$4,$5,$6,$7)", rid, tries, datetime.now(UTC), elapsed, p.status,
                    len(p.body), p.error or None)
        return p


# ---- reading pages ------------------------------------------------------------------------------

def find_platform(page: Page) -> tuple[str, str] | None:
    """(platform, token or '') if the page hands its jobs to a hiring platform."""
    text = page.body.decode("utf-8", "replace")
    tree = page.tree
    urls = [page.final_url, *(u for u, _ in page_links(tree, page.final_url))]
    urls += [n.attributes.get("src") or n.attributes.get("data-src") or "" for n in tree.css("iframe,script")]
    urls += re.findall(r"https?:(?:\\?/){2}[\w.-]*(?:greenhouse\.io|lever\.co|ashbyhq\.com|recruitee\.com|personio\.(?:de|com)|"
                       r"teamtailor\.com|workable\.com)[^\"'\s<>)]*", text)
    for u in urls:
        found = parse_url(u.replace("\\/", "/"))
        if found and found.kind in PLATFORMS:
            return found.kind, found.token
    if TEAMTAILOR_OWN_DOMAIN.search(text):
        return "teamtailor (own domain)", ""
    blob = " ".join(urls + page.hosts)
    for name, pattern in OTHER_PLATFORMS.items():
        if pattern.search(blob) or (name != "job board" and pattern.search(text)):
            return name, ""
    return None


def few_links(page: Page) -> bool:
    return len({u for u, _ in page_links(page.tree, page.final_url)}) < 8


def career_links(page: Page, pattern: re.Pattern[str] = CAREER) -> list[str]:
    """Links whose text or URL means 'careers', best first."""
    scored: dict[str, float] = {}
    own = site_key(urlsplit(page.final_url).hostname or "")
    for order, (url, node) in enumerate(page_links(page.tree, page.final_url)):
        parts = urlsplit(url)
        if re.search(r"\.(pdf|docx?|jpe?g|png)$", parts.path, re.I) or url == canonical_url(page.final_url):
            continue
        text = fold(node.text(separator=" "))[:200]
        path = fold(re.sub(r"[-_/.+]|%20", " ", parts.path + " " + (parts.hostname or "").split(".")[0]))
        score = 0.0
        if len(text) < 60 and pattern.search(text):
            score += 3 - len(text) / 60
        if pattern.search(path):
            score += 2
        if not score:
            continue
        if NOT_JOB_PATH.search(parts.path) and not pattern.search(text):
            score -= 1.5
        if site_key(parts.hostname or "") != own:
            if not (parse_url(url) or any(p.search(url) for p in OTHER_PLATFORMS.values())
                    or JOB_PATH.search(parts.netloc)):
                continue
            score -= 0.5
        if re.match(r"(?:jobs?|careers?|karriere|kariera|cariere|vacatures|stellen|jobportal|emploi)[.-]", parts.netloc):
            score += 1  # a separate jobs site beats another page about working here
        score -= parts.path.count("/") * 0.1 + order * 0.001
        scored[url] = max(score, scored.get(url, -9))
    return sorted((u for u, s in scored.items() if s > 0.3), key=lambda u: -scored[u])


def templates(url: str) -> list[str]:
    """URL patterns this link may share with its siblings: a query id varies, or the last 1-3 segments."""
    p = urlsplit(url)
    head = re.escape(f"{p.scheme}://{p.netloc}")
    params = parse_qsl(p.query, keep_blank_values=True)
    if any(re.search(r"\d", v) for _, v in params):
        names = r"&".join(rf"{re.escape(k)}=[^&]*" for k, _ in params)
        return [head + re.escape(p.path) + r"\?" + names]
    segments = p.path.strip("/").split("/")
    tail = r"/?(?:\?.*)?" if p.query else "/?"
    out = []
    for n in (1, 2, 3):  # how many segments vary
        fixed = segments[:-n]
        if len(segments) < n or (n > 1 and not JOB_PATH.search(p.netloc + "/" + "/".join(fixed))):
            break
        out.append("/".join([head, *map(re.escape, fixed), *[r"[^/?]+"] * n]) + tail)
    return out


@dataclass
class Group:
    link_re: str
    links: dict[str, str]  # url -> text
    score: float


def is_markup(body: bytes) -> bool:
    """False for adverts that are PDF, Word or image files."""
    return body.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<"


def job_group(page: Page, nav: set[str]) -> Group | None:
    """The set of sibling links that looks most like a list of jobs."""
    own = site_key(urlsplit(page.final_url).hostname or "")
    pages = set(pagination(page.tree, page.final_url)) | {canonical_url(page.final_url)}
    groups: dict[str, dict[str, str]] = {}
    for url, node in page_links(page.tree, page.final_url):
        if url in nav or url in pages or site_key(urlsplit(url).hostname or "") != own:
            continue
        if urlsplit(url).path in ("", "/"):
            continue
        text = link_text(node)
        for regex in templates(url):
            links = groups.setdefault(regex, {})
            links[url] = links.get(url) or text
    best: Group | None = None
    on_jobs_page = bool(JOB_PATH.search(urlsplit(page.final_url).path + (urlsplit(page.final_url).hostname or "")))
    for regex, links in groups.items():
        texts = [t for t in links.values() if t and not GENERIC_TEXT.fullmatch(t)]
        sample = next(iter(links))
        path = urlsplit(sample).path.rsplit("/", 1)[0] + "?" + urlsplit(sample).query
        titles = sum(bool(TITLE_WORD.search(fold(t))) for t in texts)
        share = titles / len(texts) if texts else 0
        score = 3 * share + min(len(links), 20) / 20
        score += 1.0 if JOB_PATH.search(path) else 0
        score += 0.5 if on_jobs_page else 0
        score -= 2.5 if NOT_JOB_PATH.search(path) else 0
        if texts and not 6 <= median(map(len, texts)) <= 130:
            score -= 1
        # Either the texts read like job titles, or the URLs say "job" and carry ids.
        ids = sum(bool(re.search(r"\d{3,}", u)) for u in links) / len(links)
        if share < 0.25 and not (JOB_PATH.search(path) and ids > 0.6):
            continue
        if best is None or score > best.score:
            best = Group(regex, links, score)
    return best if best and best.score >= 1.5 else None


# ---- one company --------------------------------------------------------------------------------

@dataclass
class Check:
    outcome: str
    detail: str = ""
    career_url: str | None = None
    listing_url: str | None = None
    platform: str | None = None
    token: str = ""
    needs_js: bool = False
    link_re: str | None = None
    pages: list[dict[str, Any]] = field(default_factory=list)
    sitemap_jobs: list[str] = field(default_factory=list)


def _failed(page: Page) -> Check:
    if page.error in ("robots", "blocked", "unreachable"):
        return Check(page.error, page.error + (" (robots.txt)" if page.error != "robots" else ""))
    if page.status in (401, 403, 429, 451):
        return Check("blocked", f"HTTP {page.status}")
    return Check("unreachable", page.error)


def _saved(page: Page, kind: str) -> dict[str, Any]:
    return {"url": page.final_url if kind == "listing" else page.url, "final_url": page.final_url, "type": kind,
            "sha": page.sha, "js": page.js}


async def sitemap_jobs(client: SiteClient, listing: str, link_re: str) -> list[str]:
    """Job URLs in the site's own sitemap: an independent list to compare a parser with."""
    p = urlsplit(listing)
    body = await client.pool.fetchval("SELECT body FROM robots WHERE host=$1", f"{p.scheme}://{p.netloc}")
    todo = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", body or "")[:1]
    found: set[str] = set()
    for _ in range(3):
        if not todo:
            break
        page = await client.get(todo.pop(0), "sitemap")
        if not page.ok or page.body[:2] == b"\x1f\x8b":
            continue
        urls = [u.strip() for u in re.findall(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]]+)", page.body.decode("utf-8", "replace"))]
        if b"<sitemapindex" in page.body[:3000]:
            todo = sorted((u for u in urls if JOB_PATH.search(urlsplit(u).path)), key=len)[:2] or todo
        found.update(canonical_url(u) for u in urls if re.fullmatch(link_re, canonical_url(u)))
    return sorted(found)[:3000]


async def follow(client: SiteClient, home: Page, js: bool) -> tuple[Check | None, Page | None, Group | None]:
    """From the home page to the page with the job list."""
    nav = {u for u, _ in page_links(home.tree, home.final_url)}
    platform: tuple[str, str] | None = None
    queue = career_links(home)[:2]
    if not queue:
        if job_group(home, set()) is None:
            return Check("no_career_link"), None, None
        queue = [home.final_url]
    first = queue[0]
    best: tuple[Page, Group] | None = None
    visited: set[str] = set()
    last_error: Page | None = None
    thin: Page | None = None
    while queue and len(visited) < 5:
        url = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        direct = parse_url(url)
        if direct and direct.kind in PLATFORMS:
            platform = platform or (direct.kind, direct.token)
            continue
        other = next((n for n, p in OTHER_PLATFORMS.items() if p.search(url)), None)
        if other:
            platform = platform or (other, "")
            continue
        page = await client.get(url, "listing", js=js)
        if not page.ok:
            last_error = page
            continue
        thin = thin or page
        group = job_group(page, nav - visited)
        if group and (best is None or (len(group.links), group.score) > (len(best[1].links), best[1].score)):
            best = page, group
        found = find_platform(page)
        if found and (platform is None or found[1]):
            platform = found
        if group is None or len(group.links) < MIN_JOBS:
            deeper = [u for u in career_links(page, LISTING) if u not in visited and u not in queue][:2]
            queue = deeper + queue
    if platform and (platform[0] in PLATFORMS or best is None or platform[0] != "job board"):
        return Check("platform", career_url=first, platform=platform[0], token=platform[1]), None, None
    if best is None:
        if thin is None and last_error is not None:
            out = _failed(last_error)
            out.career_url = first
            return out, None, None
        return Check("no_job_list", career_url=first), thin, None
    return None, best[0], best[1]


async def check_site(client: SiteClient, website: str, js: bool = False) -> Check:
    home = await client.get(website, "home")
    if not home.ok and home.status is None and website.startswith("http://") and home.error != "robots":
        home = await client.get("https://" + website[7:], "home")
    if not home.ok:
        return _failed(home)
    if js and few_links(home):  # the menu itself is built by a script
        home = await client.get(home.final_url, "home", js=True)
        if not home.ok:
            return _failed(home)
    problem, listing, group = await follow(client, home, js)
    if problem:
        return problem
    assert listing and group
    out = Check("candidate", career_url=listing.url, listing_url=canonical_url(listing.final_url),
                needs_js=js, link_re=group.link_re, pages=[_saved(listing, "listing")])
    links = dict(group.links)
    shared: list[str] = []
    for url in pagination(listing.tree, listing.final_url)[:2]:
        page = await client.get(url, "page", js=js)
        if page.ok:
            more = {u for u, _ in page_links(page.tree, page.final_url)
                    if re.fullmatch(group.link_re, u)} - set(links)
            if more:
                out.pages.append(_saved(page, "page"))
                shared.extend(sorted(more)[:3])
                links.update(dict.fromkeys(more, ""))
    if len(links) < MIN_JOBS:
        out.outcome, out.detail = "too_few_jobs", f"{len(links)} job links"
        return out
    first = list(group.links)
    step = max(1, len(first) // MAX_DETAILS)
    chosen = (shared[:3] + first[::step])[:MAX_DETAILS]
    good = 0
    for url in chosen:
        page = await client.get(url, "detail", js=js)
        if not page.ok and page.status in (403, 429):
            return Check("blocked", f"HTTP {page.status} on a job page", listing_url=out.listing_url)
        if page.ok and is_markup(page.body):
            has = bool(postings(page.tree))
            out.pages.append(_saved(page, "detail") | {"jsonld": has})
            good += 1
            if good == 1 and (found := find_platform(page)) and found[0] != "job board":
                return Check("platform", career_url=out.listing_url, platform=found[0], token=found[1])
    if good < MIN_JOBS:
        out.outcome, out.detail = "no_job_pages", f"{good} of {len(chosen)} job pages opened"
        return out
    if not any(p.get("jsonld") for p in out.pages):
        out.sitemap_jobs = await sitemap_jobs(client, listing.final_url, group.link_re)
    return out


def slug(website: str) -> str:
    host = (urlsplit(website).hostname or "").lower().removeprefix("www.")
    return re.sub(r"[^a-z0-9]+", "_", host).strip("_")


async def add_platform_source(pool: asyncpg.Pool, company_id: int, kind: str, token: str) -> bool:
    """A board on a platform we already read becomes a normal source. False if it was known."""
    row = await pool.fetchval(
        "INSERT INTO sources(company_id, kind, token, host_key, parser, discovered_via) "
        "SELECT $1,$2,$3,$4,$2,'career_page' WHERE NOT EXISTS "
        "(SELECT 1 FROM sources WHERE kind=$2 AND lower(token)=lower($3)) ON CONFLICT DO NOTHING RETURNING id",
        company_id, kind, token, PLATFORMS[kind].host_key)
    return row is not None


async def store(pool: asyncpg.Pool, company_id: int, website: str, c: Check, js: bool) -> None:
    detail = c.detail
    if c.outcome == "platform" and c.platform in PLATFORMS and c.token:
        try:
            PLATFORMS[c.platform].url(c.token)
            new = await add_platform_source(pool, company_id, c.platform, c.token)
            detail = f"{'new' if new else 'known'} board {c.token}"
        except ValueError:
            detail = f"unusable token {c.token}"
    await pool.execute(
        "INSERT INTO career_checks(company_id, site, outcome, detail, career_url, listing_url, platform, needs_js, "
        "link_re, pages, sitemap_jobs) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) ON CONFLICT (company_id) DO UPDATE "
        "SET outcome=EXCLUDED.outcome, detail=EXCLUDED.detail, career_url=EXCLUDED.career_url, "
        "listing_url=EXCLUDED.listing_url, platform=EXCLUDED.platform, needs_js=EXCLUDED.needs_js, "
        "link_re=EXCLUDED.link_re, pages=EXCLUDED.pages, sitemap_jobs=EXCLUDED.sitemap_jobs, checked_at=now()",
        company_id, slug(website), c.outcome, detail or None, c.career_url, c.listing_url, c.platform,
        c.needs_js or (js and c.outcome == "candidate"), c.link_re, c.pages, c.sitemap_jobs)


async def recheck_platforms() -> Counter[str]:
    """Apply the current list of platforms to the saved pages of sites that were already accepted as
    candidates. No requests. An ATS behind the apply button is fine; a page that the ATS serves is not."""
    pool = await db.create_pool(2)
    counts: Counter[str] = Counter()
    for r in await pool.fetch("SELECT company_id, site, pages FROM career_checks WHERE outcome='candidate'"):
        for p in r["pages"][:1] + [p for p in r["pages"] if p["type"] == "detail"][:1]:
            found = find_platform(Page(p["url"], p["final_url"], 200, rawstore.load(p["sha"])))
            if found and found[0] != "job board":
                await pool.execute("UPDATE career_checks SET outcome='platform', platform=$2, detail='found later' "
                                   "WHERE company_id=$1", r["company_id"], found[0])
                log.info("%s is served by %s", r["site"], found[0])
                counts[found[0]] += 1
                break
    await pool.close()
    return counts


async def worth_rendering(pool: asyncpg.Pool, run_id: int, row: asyncpg.Record) -> bool:
    """A career page without a job list, or a home page that is empty without scripts. A home page with
    a normal menu and no career link has no career page, so a browser would only waste requests."""
    if row["outcome"] == "no_job_list":
        return True
    meta = await pool.fetchval("SELECT meta FROM requests WHERE run_id=$1 AND url_hash=md5($2) AND http_status=200",
                               run_id, row["website"])
    if not meta or not meta.get("sha"):
        return False
    return few_links(Page("", meta["final_url"], 200, rawstore.load(meta["sha"])))


async def run(countries: Iterable[str] | None, limit: int | None, parallel: int, js: bool,
              redo: list[str] | None) -> Counter[str]:
    pool = await db.create_pool(8)
    run_id = await get_run(pool, "validate", f"validate:career:{datetime.now(UTC).date()}")
    if js:  # second pass: pages that show no jobs without JavaScript
        rows = await pool.fetch(
            "SELECT c.id, c.website, c.country, k.outcome FROM companies c JOIN career_checks k ON k.company_id=c.id "
            "WHERE k.outcome IN ('no_job_list','no_career_link') AND k.detail IS DISTINCT FROM 'rendered' "
            "AND ($1::text[] IS NULL OR c.country = ANY($1)) ORDER BY c.id LIMIT $2", countries, limit)
        rows = [r for r in rows if await worth_rendering(pool, run_id, r)]
    else:
        rows = await pool.fetch(
            "SELECT c.id, c.website, c.country FROM companies c LEFT JOIN career_checks k ON k.company_id=c.id "
            "WHERE c.origin='wikidata' AND (k.company_id IS NULL OR k.outcome = ANY($3)) "
            "AND ($1::text[] IS NULL OR c.country = ANY($1)) ORDER BY c.id LIMIT $2", countries, limit, redo or [])
    counts: Counter[str] = Counter()
    sem = asyncio.Semaphore(parallel)

    async with Browser() if js else _nothing() as browser:
        client = SiteClient(pool, run_id, browser)

        async def one(row: asyncpg.Record) -> None:
            async with sem:
                rawstore.check_disk()
                try:
                    async with asyncio.timeout(420):
                        result = await check_site(client, row["website"], js)
                except TimeoutError:
                    result = Check("unreachable", "site took too long")
                except rawstore.DiskFull:
                    raise
                except Exception as e:  # noqa: BLE001 - one odd site must not stop the others
                    log.exception("%s", row["website"])
                    result = Check("error", f"{type(e).__name__}: {e}"[:200])
                if js and result.outcome in ("no_job_list", "no_career_link"):
                    result.detail = "rendered"
                try:
                    await store(pool, row["id"], row["website"], result, js)
                except asyncpg.UniqueViolationError:
                    log.warning("site of %s is already checked", row["website"])
                counts[result.outcome] += 1
                if sum(counts.values()) % 50 == 0:
                    log.info("%d of %d: %s", sum(counts.values()), len(rows), dict(counts))

        await asyncio.gather(*(one(r) for r in rows))
        await client.http.aclose()
    await finish_run(pool, run_id)
    await pool.close()
    return counts


class _nothing:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_: object) -> None:
        return None


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--limit", type=int)
    p.add_argument("--countries", nargs="*")
    p.add_argument("--parallel", type=int, default=100)
    p.add_argument("--js", action="store_true", help="render pages that showed no jobs in plain HTTP")
    p.add_argument("--redo", nargs="*", help="check again the companies with these outcomes")
    p.add_argument("--recheck-platforms", action="store_true", help="look for platforms in saved pages again")
    a = p.parse_args()
    if a.recheck_platforms:
        log.info("%s", dict(asyncio.run(recheck_platforms())))
        return
    parallel = 8 if a.js else a.parallel  # the browser itself never opens more than 4 pages
    log.info("%s", dict(asyncio.run(run(a.countries, a.limit, parallel, a.js, a.redo))))


if __name__ == "__main__":
    main()
