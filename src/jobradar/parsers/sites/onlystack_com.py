"""Parser for the OnlyStack careers pages."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"^/careers/([^/]+)/?$")
EMPLOYMENT = re.compile(r"full.?time|part.?time|contract|intern|freelance|temporary", re.I)
PLACE = re.compile(r"remote|hybrid|on.?site", re.I)
NO_JOBS = re.compile(r"no (open |current )?(roles|positions|openings|jobs|vacancies)", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def meta_fields(line: str) -> dict:
    """Split 'Department · Full-time · Remote'; any of the parts may be absent."""
    out = {}
    for part in filter(None, (p.strip() for p in line.split("·"))):
        if EMPLOYMENT.search(part):
            out["employment_type"] = part
        elif PLACE.search(part) or "department" in out:
            out["location_raw"] = part
            found = PLACE.search(part)
            if found:
                word = found.group(0).lower()
                out["workplace"] = word if word in ("remote", "hybrid") else "onsite"
        else:
            out["department"] = part
    return out


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    h1 = tree.css_first("main header h1")
    if h1 is None:
        raise ParseError("no job title")
    header = h1.parent
    parts, meta, seen_header = [], "", False
    for child in header.iter():
        if child.tag == "h1":
            break
        meta = text(child)
    # job text: the summary and the blocks after the header, up to the apply block
    for child in header.parent.iter():
        if child.tag == "header":
            seen_header = True
            parts += [p.html for p in child.css("h1 ~ p")]
        elif seen_header:
            if child.tag == "nav" or child.css_first("a[href^='mailto:'], form, #other-roles"):
                break
            parts.append(child.html)
    if not parts:
        raise ParseError("no job text")
    job = ParsedJob(job_id(ctx.url), ctx.url, text(h1),
                    description_html="".join(parts), **meta_fields(meta))
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    h1 = tree.css_first("main header h1")
    if h1 is None or not text(h1).lower().startswith("careers"):
        raise ParseError("not the careers list")
    section = h1.parent
    while section.tag != "section" and section.parent is not None:
        section = section.parent
    box = section.css_first("ul")
    links = box.css("li a[href]") if box else []
    jobs = []
    for a in links:
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if not JOB_PATH.match(urlsplit(url).path):
            continue
        title = text(a.css_first("span > span:nth-child(2)"))
        if not title:
            raise ParseError(f"no title for {url}")
        meta = text(a.css_first("span > span:nth-child(1)"))
        jobs.append(ParsedJob(job_id(url), url, title, **meta_fields(meta)))
    if not jobs and not NO_JOBS.search(text(section)):
        raise ParseError("no job list")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
