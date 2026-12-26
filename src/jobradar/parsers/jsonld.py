"""Generic parser for career sites: schema.org JobPosting on job pages, links on listing pages.

A listing page gives one item per link that matches `link_re` (request meta), because a listing rarely
carries JobPosting data itself. The job page gives the real fields. Both use the URL as the id, so
they describe the same row. `hiringOrganization.contactPoint`, `applicationContact` and similar
fields are never read: they hold people.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import tldextract
from selectolax.lexbor import LexborHTMLParser

# Absolute, because the parser agent's runner loads this file on its own.
from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, number, parse_date

VERSION = "1"

TRACKING = re.compile(r"utm_\w+|fbclid|gclid|ref|referrer|source|src|_gl|_ga|mc_\w+|sid|phpsessid", re.I)
GENERIC_TEXT = re.compile(
    r"\W*(read more|more|learn more|details?|view( job| details)?|apply( now)?|see more|open|plačiau|"
    r"skaityti( plačiau)?|daugiau|vairāk|lasīt( vairāk)?|uzzināt vairāk|loe (edasi|lähemalt|rohkem)|vaata( lähemalt)?|"
    r"mehr( erfahren)?|zum (job|stellenangebot)|en savoir plus|voir( l'offre)?|więcej|zobacz( więcej)?|"
    r"leer más|ver( más)?|scopri di più|dettagli|lees (meer|verder)|bekijk( vacature)?|läs mer|les mer|læs mere|"
    r"lue lisää|kandidatuoti|pieteikties|kandideeri|bewerben)\W*", re.I)


_tld = tldextract.TLDExtract(suffix_list_urls=())  # the bundled list, no download


def site_key(host: str) -> str:
    """The registered domain: www.acme.lt and jobs.acme.lt are one site and share one rate limit."""
    return _tld(host).top_domain_under_public_suffix or host.lower()


def same_site(a: str, b: str) -> bool:
    return site_key(urlsplit(a).hostname or "") == site_key(urlsplit(b).hostname or "")


COUNTRY_TLDS = set("lt lv ee pl fi se dk no de nl be fr es it at ch cz ie pt uk sk hu ro si hr is lu bg gr".split())


def site_country(url: str) -> str | None:
    """Country of a national domain. The last resort when a company's own page names no country, as
    small national employers rarely do; .com and .eu say nothing."""
    tld = (urlsplit(url).hostname or "").rsplit(".", 1)[-1].lower()
    return {"uk": "GB"}.get(tld, tld.upper()) if tld in COUNTRY_TLDS else None


def canonical_url(url: str) -> str:
    """The same page always gets the same text: no fragment, no tracking parameters."""
    p = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                       if not TRACKING.fullmatch(k)])
    host = p.netloc.lower().removesuffix(":443" if p.scheme.lower() == "https" else ":80")
    return urlunsplit((p.scheme.lower(), host, p.path or "/", query, ""))


def url_id(url: str) -> str:
    """Job id for sites without their own: path and query of the canonical URL."""
    p = urlsplit(canonical_url(url))
    return (p.path.rstrip("/") or "/") + (f"?{p.query}" if p.query else "")


# ---- JSON-LD ------------------------------------------------------------------------------------

def _walk(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, list):
        for item in node:
            yield from _walk(item)
    elif isinstance(node, dict):
        types = node.get("@type")
        names = types if isinstance(types, list) else [types]
        if any(str(t).rsplit("/", 1)[-1] == "JobPosting" for t in names if t):
            yield node
            return
        for key in ("@graph", "itemListElement", "item", "mainEntity", "mainEntityOfPage", "about"):
            if key in node:
                yield from _walk(node[key])


def postings(tree: LexborHTMLParser) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for script in tree.css("script"):
        if "ld+json" not in (script.attributes.get("type") or "").lower():
            continue
        raw = (script.text() or "").strip().removeprefix("<!--").removesuffix("-->")
        try:
            # strict=False: raw line breaks inside strings are common and harmless.
            data = json.loads(raw, strict=False)
        except ValueError:
            try:
                data = json.loads(re.sub(r",\s*([}\]])", r"\1", raw), strict=False)
            except ValueError:
                continue
        out.extend(_walk(data))
    return out


def _text(value: Any) -> str | None:
    """First usable text of a value that may be a string, a list or a node with a name."""
    if isinstance(value, list):
        parts = [t for t in (_text(v) for v in value) if t]
        return ", ".join(dict.fromkeys(parts)) or None
    if isinstance(value, dict):
        return _text(value.get("name") or value.get("value") or value.get("@value"))
    if value is None or isinstance(value, bool):
        return None
    return html.unescape(str(value)).strip() or None


def _place(value: Any) -> tuple[str | None, str | None]:
    """(location text, country) from jobLocation. Several places are joined with '; '."""
    texts: list[str] = []
    country: str | None = None
    for loc in value if isinstance(value, list) else [value]:
        if isinstance(loc, str):
            texts.append(loc)
            continue
        if not isinstance(loc, dict):
            continue
        address = loc.get("address") or loc
        if isinstance(address, list):
            address = address[0] if address else {}
        if isinstance(address, str):
            texts.append(address)
            continue
        found = _text(address.get("addressCountry"))
        country = country or found
        parts = [_text(address.get(k)) for k in ("addressLocality", "addressRegion")]
        text = ", ".join(dict.fromkeys(p for p in [*parts, found] if p)) or _text(loc.get("name"))
        if text:
            texts.append(text)
    return "; ".join(dict.fromkeys(texts)) or None, country


def _salary(value: Any) -> dict[str, Any]:
    if isinstance(value, list):
        value = value[0] if value else None
    if not isinstance(value, dict):
        return {}
    inner = value.get("value")
    amount = inner if isinstance(inner, dict) else value
    single = number(amount.get("value")) if not isinstance(amount.get("value"), dict) else None
    low = number(amount.get("minValue")) or single or number(inner if not isinstance(inner, dict) else None)
    return {
        "salary_min": low, "salary_max": number(amount.get("maxValue")) or single,
        "salary_currency": _text(value.get("currency") or value.get("salaryCurrency") or amount.get("currency")),
        "salary_period": _text(amount.get("unitText")),
    }


def job_from_posting(p: dict[str, Any], url: str, external_id: str) -> ParsedJob | None:
    title = _text(p.get("title") or p.get("name"))
    if not title:
        return None
    location, country = _place(p.get("jobLocation"))
    remote = "TELECOMMUTE" in str(p.get("jobLocationType") or "").upper()
    if location is None and remote:
        location = _text(p.get("applicantLocationRequirements"))
    body = [_text(p.get(k)) for k in ("description", "responsibilities", "qualifications", "skills")]
    return ParsedJob(
        external_id=external_id, url=url, title=title, location_raw=location, country=country,
        description_html="\n<br>".join(dict.fromkeys(b for b in body if b)) or None,
        workplace="remote" if remote else None, employment_type=_text(p.get("employmentType")),
        requisition_id=_text(p.get("identifier")), department=_text(p.get("occupationalCategory")),
        published_at=parse_date(p.get("datePosted")), **_salary(p.get("baseSalary")),
    )


# ---- pages --------------------------------------------------------------------------------------

def link_text(node: Any) -> str:
    """Text of a job link. For 'Read more' links the title is the nearest heading around the link."""
    heading = node.css_first("h1,h2,h3,h4,h5,h6")
    text = " ".join((heading or node).text(separator=" ").split())
    if text and not GENERIC_TEXT.fullmatch(text):
        return text
    parent = node.parent
    for _ in range(4):
        if parent is None or parent.tag in ("body", "html"):
            break
        headings = parent.css("h1,h2,h3,h4,h5,h6")
        if headings:
            return " ".join(headings[0].text(separator=" ").split()) if len(headings) == 1 else ""
        parent = parent.parent
    return " ".join((node.attributes.get("title") or node.attributes.get("aria-label") or "").split())


def base_url(tree: LexborHTMLParser, url: str) -> str:
    node = tree.css_first("base[href]")
    return urljoin(url, node.attributes.get("href") or "") if node else url


def page_links(tree: LexborHTMLParser, url: str) -> Iterator[tuple[str, Any]]:
    base = base_url(tree, url)
    for node in tree.css("a[href]"):
        href = (node.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        try:
            full = urljoin(base, href)
            if urlsplit(full).scheme in ("http", "https"):
                yield canonical_url(full), node
        except ValueError:
            continue


NEXT_PAGE = re.compile(r"(?:[?&](?:page|p|pg|paged|puslapis|lapa|lk|seite|strona|pagina|sida|side|sivu|start|offset)"
                       r"(?:%5b\w*%5d)?=|/(?:page|puslapis|lapa|seite|strona|pagina)/)(\d+)", re.I)


def pagination(tree: LexborHTMLParser, url: str) -> list[str]:
    """Links to other pages of the same listing."""
    here = urlsplit(canonical_url(url))
    out = []
    root = NEXT_PAGE.sub("", canonical_url(url)).rstrip("/?&")
    for link, _ in page_links(tree, url):
        parts = urlsplit(link)
        if parts.netloc != here.netloc or not NEXT_PAGE.search(link) or link == canonical_url(url):
            continue
        if NEXT_PAGE.sub("", link).rstrip("/?&") == root:
            out.append(link)
    return list(dict.fromkeys(out))


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    found = postings(tree)
    if ctx.page_type == "detail":
        for p in found:
            job = job_from_posting(p, ctx.url, url_id(ctx.url))
            if job:
                return ParseResult([job], complete=False)
        raise ParseError("no JobPosting on the job page")
    pattern = ctx.meta.get("link_re")
    jobs: dict[str, ParsedJob] = {}
    details: list[tuple[str, str]] = []
    if pattern:
        for link, node in page_links(tree, ctx.url):
            if not re.fullmatch(pattern, link):
                continue
            text = link_text(node)
            key = url_id(link)
            if key not in jobs:
                details.append((link, "detail"))
                jobs[key] = ParsedJob(key, link, text)
            elif not jobs[key].title:
                jobs[key].title = text
    else:
        for i, p in enumerate(found):
            link = canonical_url(urljoin(ctx.url, _text(p.get("url")) or f"?posting={i}"))
            job = job_from_posting(p, link, url_id(link))
            if job:
                jobs[job.external_id] = job
    if not jobs and not found:
        raise ParseError("no job links and no JobPosting on the listing page")
    more = [(u, "page") for u in pagination(tree, ctx.url)]
    return ParseResult([j for j in jobs.values() if j.title], next_urls=more + details)
