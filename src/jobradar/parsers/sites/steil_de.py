"""Parser for the Steil Holding career site (TYPO3 ext "karriere")."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/stellenangebot/([^/?#]+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def build(section: LexborNode, url: str, heading: str) -> ParsedJob:
    fields = {text(dt).rstrip(":"): text(dt_next) for dt, dt_next in
              zip(section.css("header dt"), section.css("header dd"))}
    location = fields.get("Arbeitsort/Niederlassung") or None
    title = heading
    if location:  # headings end in " - <location>"
        title = re.sub(rf"\s+[-–—|]\s*{re.escape(location)}\s*$", "", title)
    if not title:
        raise ParseError(f"no title for {url}")
    # The JSON-LD is often not valid JSON (unescaped quotes), so read it with a regex
    script = section.css_first("script[type='application/ld+json']")
    date = re.search(r'"datePosted"\s*:\s*"([^"]+)"', script.text()) if script else None
    return ParsedJob(
        external_id=job_id(url), url=url, title=title, location_raw=location,
        department=fields.get("Unternehmensbereich") or None,
        employment_type=fields.get("Art") or None,
        published_at=parse_date(date.group(1)) if date else None,
    )


def parse_detail(tree: LexborHTMLParser, url: str) -> ParseResult:
    section = tree.css_first("section.ext-karriere-job-posting")
    if section is None:
        raise ParseError("no job posting")
    job = build(section, url, text(section.css_first(".ext-karriere-page-headline")))
    # header = facts, footer = application address and contact
    for node in section.css("header, footer, script, style, form"):
        node.decompose()
    if text(section):
        job.description_html = section.html
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx.url)
    box = tree.css_first("div.tx-karriere #accordion")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for panel in box.css("div.panel-accordion"):
        a = panel.css_first(".panel-title a[href]")
        if a is None:
            raise ParseError("job without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        jobs[url] = build(panel, url, text(a))
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
