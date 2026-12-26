"""Parser for the Schulz Systemtechnik career site (schulz.st)."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_URL = re.compile(r"/job-(\d+)-[^/?#]+/?(?:[?#]|$)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+\d{2}|\b0)[\d ()/.\u00a0\u2013-]{7,}\d")


def clean(value) -> str | None:
    return " ".join(value.split()) or None if value else None


def text(node) -> str | None:
    return clean(node.text()) if node else None


def job_id(url: str) -> str:
    m = JOB_URL.search(url)
    if not m:
        raise ParseError(f"not a job page: {url}")
    return m.group(1)


def fields(teaser) -> dict:
    """The list items of a teaser, keyed by the title of their icon."""
    out = {}
    for li in teaser.css("li"):
        spans = li.css("span")
        if len(spans) > 1 and spans[0].attributes.get("title"):
            out[spans[0].attributes["title"]] = text(spans[-1])
    return out


def posting(tree) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            # strict=False: the description holds raw line breaks
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        for item in data.get("@graph", [data]):
            if item.get("@type") == "JobPosting":
                return item
    return {}


def description(tree) -> str | None:
    box = tree.css_first("main .content__wrapper")
    if box is None:
        raise ParseError("no job content")
    parts = []
    node = box.child
    while node is not None:
        classes = (node.attributes.get("class") or "").split() if node.tag != "-text" else []
        # everything from the application process on is the same on every page
        if {"process", "onboarding", "teaser"} & set(classes):
            break
        if node.tag == "h2" and text(node) in ("Bewerbungsprozess", "Onboarding"):
            break
        if node.tag not in ("-text", "-comment") and not {"hero", "spacer"} & set(classes):
            if text(node):
                parts.append(node.html)
        node = node.next
    return PHONE.sub("", EMAIL.sub("", "\n".join(parts))) or None


def locality(job: dict) -> str | None:
    places = job.get("jobLocation") or []
    if isinstance(places, dict):
        places = [places]
    names = [clean((p.get("address") or {}).get("addressLocality")) for p in places]
    return ", ".join(dict.fromkeys(n for n in names if n)) or None


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    external_id = job_id(ctx.url)
    title = text(tree.css_first("h1.hero__title"))
    if not title:
        raise ParseError("no job title")
    # subtitle is "<entry level> / <place>", the level may be empty
    subtitle = text(tree.css_first(".hero__subtitle")) or ""
    level, _, place = subtitle.rpartition("/ ")
    job = posting(tree)
    # datePosted is not used: it is the time the page was generated
    return ParseResult([ParsedJob(
        external_id=external_id, url=ctx.url, title=title,
        description_html=description(tree),
        location_raw=locality(job) or clean(place),
        employment_type=clean(level.strip(" /")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("main .teaser-wrapper")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for teaser in tree.css("main .teaser-wrapper .teaser"):
        a = teaser.css_first("a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if not JOB_URL.search(url):
            continue
        title = text(teaser.css_first(".teaser__title"))
        if not title:
            raise ParseError(f"no title for {url}")
        info = fields(teaser)
        jobs[url] = ParsedJob(
            job_id(url), url, title,
            location_raw=info.get("Arbeitsort"),
            department=info.get("Unternehmensbereich"),
            employment_type=info.get("Einstieg als"),
        )
    # teasers without any job link mean the markup changed, not that there are no jobs
    if not jobs and box.css_first(".teaser a[href]"):
        raise ParseError("no job links in the list")
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])
