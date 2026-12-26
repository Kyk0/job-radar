"""Parser for the career site of Böckmann Fahrzeugwerke."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/stellenangebote/job/([^/?#]+)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+49|\b0\d{2,5}[\s/-])[\d\s/()-]{5,}\d")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(tree: LexborHTMLParser) -> str:
    parts = []
    # The teaser in the header card belongs to the advert.
    for p in tree.css("main .stage-header .card p, main .stage-header .card ul"):
        if text(p):
            parts.append(p.html)
    # Only text blocks: leaves out breadcrumbs, contact person, form and social links.
    for section in tree.css("main .main__content section"):
        classes = (section.attributes.get("class") or "").split()
        if any(c == "list-with-title" or c.endswith("text") for c in classes):
            parts.append(section.html)
    return PHONE.sub("", EMAIL.sub("", "\n".join(parts)))


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    main = tree.css_first("main")
    if main is None:
        raise ParseError("no main content")

    if ctx.page_type == "detail":
        title = text(main.css_first("h1"))
        # An application form or contact block marks a job page, not the list or an error page.
        if not title or not main.css_first(".job_application_form, section.list-with-title"):
            raise ParseError("not a job page")
        return ParseResult([ParsedJob(
            external_id=job_id(ctx.url), url=ctx.url, title=title,
            description_html=description(tree) or None,
        )], complete=False)

    jobs: dict[str, ParsedJob] = {}
    items = main.css(".list-job-item")
    for item in items:
        a = item.css_first("a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc or not JOB_PATH.search(url):
            continue
        title = text(item.css_first("h3, h2, h4"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[job_id(url)] = ParsedJob(job_id(url), url, title,
                                      location_raw=text(item.css_first("p")) or None)

    if not items:
        # There is no wrapper around the items, so the section heading proves the page is intact.
        intact = any("Offene Positionen" in text(h) for h in main.css("h2, h3"))
        linked = any(JOB_PATH.search(a.attributes.get("href") or "") for a in main.css("a[href]"))
        if not intact or linked:
            raise ParseError("no job list")

    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
