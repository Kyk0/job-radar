"""Parser for the SWU (Stadtwerke Ulm/Neu-Ulm) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"/stellenanzeige/([^/]+)/?$")
STELLEN_ID = re.compile(r"\s*[-–|,(]*\s*Stellen-?ID\s*:?\s*([\w-]*\d[\w/-]*)\)?\s*$", re.I)


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("[data-testid=jobs-listing-container]")
    if box is None:
        raise ParseError("no job container")
    title = text(box.css_first("[data-testid=job-title]"))
    req = STELLEN_ID.search(title)
    title = STELLEN_ID.sub("", title)
    if not title:
        raise ParseError("no job title")

    # drop the PDF download line and anything that names a contact's mail or phone
    for node in box.css(".rte-content p, .rte-content li"):
        markup = node.html or ""
        if re.search(r'href="[^"]*\.pdf|mailto:|tel:|[\w.+-]+@[\w-]+\.\w+', markup, re.I):
            node.decompose()
    # text sections have .rte-content; the button rows do not
    parts = []
    for child in box.iter():
        rich = child.css_first(".rte-content")
        if rich is not None and text(rich):
            parts.append(child.html)

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="\n".join(parts),
        location_raw=text(box.css_first("[data-testid=job-location]")) or None,
        requisition_id=req.group(1) if req else None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    # there are several lists: the company itself and its subsidiaries
    boxes = tree.css("[data-testid=jobs-listing-container]")
    if not boxes:
        raise ParseError("no job list")
    jobs = {}
    host = urlsplit(ctx.url).netloc
    for box in boxes:
        for a in box.css("a[data-testid=job-item][href]"):
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            if urlsplit(url).netloc != host:
                continue
            title = STELLEN_ID.sub("", text(a.css_first("[data-testid=job-title]")))
            if not title:
                raise ParseError(f"no title for {url}")
            key = job_id(url)
            jobs[key] = ParsedJob(
                key, url, title,
                location_raw=text(a.css_first("[data-testid=job-location]")) or None,
            )
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
