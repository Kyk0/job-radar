"""Parser for the Arri career site."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+\s*(@|\(at\)|\[at\])\s*[\w-]+\.\w+")
PHONE = re.compile(r"(\+\d{2}|\b(Tel|Phone|Telefon)\b)[\s.:()/-]*\d[\d\s()/-]{5,}")


def job_id(url: str) -> str:
    values = parse_qs(urlsplit(url).query).get("jobId")
    if not values:
        raise ParseError(f"no job id in {url}")
    return values[0]


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def clean_title(value: str) -> str:
    # "*" points to the diversity footnote at the end of the advert
    return " ".join(value.replace("*", " ").split())


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.ci-job-detail-wrapper")
    if box is None:
        raise ParseError("no job detail container")
    title = clean_title(text(box.css_first(".ci-job-detail-title")) or text(tree.css_first("h1")))
    if not title:
        raise ParseError("no job title")
    location = text(box.css_first(".ci-job-detail-fact-location")) or None

    parts = []
    # the introduction (company text), title and fact/contact blocks are left out
    for section in box.css("div.ci-job-detail-section"):
        if section.css_first(".ci-job-detail-title, .ci-job-fact-container"):
            continue
        for node in section.css("p, li"):
            content = text(node)
            if EMAIL.search(content) or PHONE.search(content) or node.css_first("a[href^='mailto:'], a[href^='tel:']"):
                node.decompose()
        if text(section):
            parts.append(section.html)

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, location_raw=location,
        description_html="\n".join(parts) or None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("[data-ci-module-list-module]")
    if box is None:
        raise ParseError("no job list container")
    jobs: dict[str, ParsedJob] = {}
    items = box.css(".ci-list-module-item")
    for item in items:
        link = item.css_first("a.ci-list-module-title[href]")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if "jobId=" not in url:
            continue
        key = job_id(url)
        jobs[key] = ParsedJob(
            external_id=key, url=url, title=clean_title(text(link)),
            location_raw=text(item.css_first(".ci-job-detail-fact-location"))
            or item.attributes.get("data-job_venue") or None,
            department=item.attributes.get("data-job_departement") or None,
        )
    if items and not jobs:
        raise ParseError("list items without job links")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
