"""Parser for the Itzehoer Versicherungen field-sales career pages."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_PATH = re.compile(r"/karriere/offene-stellen/([^/]+)\.xhtml$")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def clean_title(title: str) -> str:
    # List titles append agency owner name, town and hours after the gender marker.
    m = re.match(r"(.*?\(\s*[mwdfx](?:\s*[/|,]\s*[mwdfx])+\s*\))", title)
    return m.group(1) if m else title


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def posting(tree: LexborHTMLParser) -> dict:
    for node in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = clean_title(text(tree.css_first("h1")))
    hero = tree.css_first("div.header-hero--news")
    if hero is None or not title:
        raise ParseError("no job header")
    facts, parts = {}, []
    node = hero.next
    while node is not None:
        classes = (node.attributes.get("class") or "").split() if node.tag == "div" else []
        if "ihr-ansprechpartner" in classes:
            break
        if "wrapper" in classes:
            found = {}
            for p in node.css("p"):
                m = re.match(r"(Ort|Arbeitszeit|Starttermin)\s*:\s*(.*)", text(p))
                if m:
                    found[m.group(1)] = m.group(2)
            if found:
                facts.update(found)
            else:
                for junk in node.css("script, style, form, img, .ihr-ansprechpartner, a.cta--sized, "
                                     "a[href*='bewerbungsformular'], a[href^='mailto:'], a[href^='tel:']"):
                    junk.decompose()
                if text(node):
                    parts.append(node.html)
        node = node.next

    data = posting(tree)
    place = data.get("jobLocation")
    if isinstance(place, list):
        place = place[0] if place else None
    address = (place or {}).get("address") or {}
    location = " ".join(filter(None, (address.get("postalCode"), address.get("addressLocality"))))
    if not location:
        # "Ort" may start with the agency owner's name: keep only the last part.
        location = facts.get("Ort", "").split(",")[-1].strip()
    description = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", "\n".join(parts))
    employment = facts.get("Arbeitszeit") or data.get("employmentType")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None, location_raw=location or None,
        employment_type=employment if isinstance(employment, str) else None,
        published_at=parse_date(data["datePosted"]) if data.get("datePosted") else None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.teaser-career")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("ul.teaser__list li a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc or not JOB_PATH.search(urlsplit(url).path):
            continue
        title = clean_title(text(a.css_first("h3")))
        if title:
            jobs[url] = ParsedJob(job_id(url), url, title)
    if not jobs and not re.search(r"(?i)\bkeine\b[^.]*\b(stellen|stellenangebote)\b", text(box)):
        raise ParseError("job list is empty without a notice")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
