"""Parser for the career site of PIERRET sa (pierret.net)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/offres-d-emplois/([^/]+)/?$")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def clean_title(title: str) -> str:
    # some list headings are SEO titles: "Title (H/F) – Emploi | Company"
    return re.sub(r"\s*[–—|-]\s*Emploi\b.*$", "", title).strip()


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    card = tree.css_first("main .c-job-detail-card")
    if card is None:
        raise ParseError("no job card")
    title = text(card.css_first(".c-job-detail-card__title"))
    if not title:
        raise ParseError("no job title")
    props = [text(n) for n in card.css(".c-job-detail-card__property-item")]
    extra = {}
    if len(props) >= 2:
        extra = {"employment_type": props[0] or None, "location_raw": props[1] or None}
    for node in card.css(".c-job-detail-card__title, .c-job-detail-card__bottom"):
        node.decompose()
    parts = [card.html]
    body = tree.css_first("main .dlw-collapsibles")
    if body is not None:
        parts.append(body.html)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="\n".join(parts), **extra,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("#specific-search-widget")
    if box is None:
        raise ParseError("no job search widget")
    jobs: dict[str, ParsedJob] = {}
    for a in box.css(".c-general-search-card a.c-general-search-card__link[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        if parts.netloc.removeprefix("www.") != "pierret.net" or not JOB_PATH.search(parts.path):
            continue
        location = employment = None
        for tag in a.css(".c-general-search-card__tag"):
            separator = tag.css_first(".c-general-search-card__tag-separator")
            if separator is None:
                employment = text(tag) or None
            else:
                separator.decompose()
                location = text(tag) or None
        jobs[url] = ParsedJob(
            job_id(url), url, clean_title(text(a.css_first("h2"))),
            location_raw=location, employment_type=employment,
        )

    count = re.search(r"(\d+)\s+sur\s+(\d+)\s+résultats?", text(box.css_first(".c-search-results-footer")))
    total = int(count.group(2)) if count else None
    if not jobs and total != 0:
        raise ParseError("no job cards and no statement that there are none")
    found = list(jobs.values())
    return ParseResult(
        found, complete=total is None or len(found) >= total,
        next_urls=[(j.url, "detail") for j in found], expected_count=total,
    )
