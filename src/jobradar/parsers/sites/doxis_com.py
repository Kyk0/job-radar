"""Parser for the Doxis career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/about-us/careers/([^/]+?)(?:\.html)?/?$")
EMAIL = re.compile(r"[\w.+-]+(?:@|\s*\(at\)\s*|\s*\[at\]\s*)[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+|\b00)\d{2}[\d\s()/.–-]{6,}\d")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str | None:
    m = JOB_PATH.search(urlsplit(url).path)
    return m.group(1) if m else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.ce_job_detail")
    title = text(box.css_first("h1")) if box else ""
    external_id = job_id(ctx.url)
    if not title or not external_id:
        raise ParseError("not a job page")
    location = text(box.css_first(".ser_jobs_location h3")) or None
    employment = text(box.css_first(".ser-jobs-header-worktime")) or None

    parts = []
    for part in box.css(".ser-jobs-intro, .ser_jobs_content_block"):
        for junk in part.css("h1, .ser-jobs-header-worktime, .ser_jobs_recommend, "
                             ".ser_jobs_contact, form, script, style, img"):
            junk.decompose()
        # the advert text may itself name a contact address or number
        for node in part.css("p, li"):
            content = node.text(separator=" ")
            if EMAIL.search(content) or PHONE.search(content) or node.css_first(
                    "a[href^='mailto:'], a[href^='tel:']"):
                node.decompose()
        if text(part):
            parts.append(part.html)

    return ParseResult([ParsedJob(
        external_id=external_id, url=ctx.url, title=title,
        description_html="\n".join(parts) or None,
        location_raw=location, employment_type=employment,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("ul.serjobs_list")
    if box is None:
        raise ParseError("no job list")
    host = urlsplit(ctx.url).netloc.removeprefix("www.")
    jobs: dict[str, ParsedJob] = {}
    items = box.css("li.serjobs_list_item")
    for li in items:
        a = li.css_first("a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, (a.attributes.get("href") or "").strip())
        external_id = job_id(url)
        if not external_id or urlsplit(url).netloc.removeprefix("www.") != host:
            continue
        # spans are: title with department, then location
        spans = [c for c in li.iter() if c.tag == "span"]
        jobs[external_id] = ParsedJob(
            external_id=external_id, url=url, title=text(a),
            location_raw=(text(spans[1]) if len(spans) > 1 else "") or None,
            department=(li.attributes.get("data-division") or "").strip() or None,
        )
    if items and not jobs and not box.css("a[href]"):
        raise ParseError("job list items have no links")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
