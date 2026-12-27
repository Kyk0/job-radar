"""Parser for the Heinrich Schmid (DE) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# Only the German section: /ch/karriere/jobs/ is the Swiss site. Slugs may contain "/".
JOB_PATH = re.compile(r"^/karriere/jobs/(.+?)/?$")


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.jobs-inner-content")
    title = text(content.css_first("h1")) if content else ""
    if not title:
        raise ParseError("no job text")
    # one apply button per location; speculative adverts have none with a place
    places = []
    for a in tree.css("a.btn-jobs[title]"):
        m = re.match(r"Bewerben in (.+)", (a.attributes.get("title") or "").strip())
        if m and m.group(1) not in places:
            places.append(m.group(1))
    for node in content.css("h1, form, script, style, hr"):
        node.decompose()
    part_time = "Teilzeit" in title
    full_time = "Vollzeit" in title or "Voll- oder" in title
    kind = "Vollzeit/Teilzeit" if part_time and full_time else "Teilzeit" if part_time else None
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=content.html, location_raw="; ".join(places) or None,
        employment_type=kind,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.jobsListView")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for card in box.css("div.filter-content"):
        a = card.css_first(".card-title a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, (a.attributes.get("href") or "").strip())
        parts = urlsplit(url)
        if parts.netloc != urlsplit(ctx.url).netloc or not JOB_PATH.match(parts.path):
            continue
        title = text(a.css_first("strong"))
        if not title:
            continue
        department = (card.attributes.get("data-activity") or "").strip()
        jobs.setdefault(url, ParsedJob(
            job_id(url), url, title,
            department=department if department not in ("", "undefined") else None,
        ))
    if not jobs and box.css_first("div.filter-content"):
        raise ParseError("job cards not understood")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
