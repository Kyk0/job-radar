"""Parser for karriere.kid.no (Kid interiør, NO)."""
import re
from html import unescape
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

BREAKS = r"(<br[^>]*>|</?(?:p|li|div|ul|ol|h[1-6]|table|tr|td)\b[^>]*>)"
CONTACT = re.compile(
    r"[\w.+-]+@[\w-]+\.\w+|\+47[\s\d]{8,}|\b\d{3} ?\d{2} ?\d{3}\b|\b\d{2} \d{2} \d{2} \d{2}\b"
    r"|\bkontaktperson|\b(?:ta|tar)\s+(?:gjerne\s+)?kontakt\s+(?!med\s+kunde)"
    r"|\bkontakt\s+(?:gjerne\s+)?(?:\w+leder|\w*sjef|leder)\b",
    re.I,
)


def job_id(url: str) -> str:
    m = re.search(r"/jobs/(\d+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def without_contacts(markup: str) -> str:
    # The advert often ends with a named contact person: drop those lines.
    parts = re.split(BREAKS, markup)
    for i in range(0, len(parts), 2):
        plain = " ".join(unescape(re.sub(r"<[^>]+>", "", parts[i])).split())
        if CONTACT.search(plain) or "mailto:" in parts[i] or "tel:" in parts[i]:
            parts[i] = ""
    return "".join(parts)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.position-description div.job-text")
    title = text(tree.css_first("div.position-title h1"))
    if content is None or not title:
        raise ParseError("no job text or title")
    places = [text(n) for n in tree.css(".position-tags-columns .tag-container.locations span.tag")]
    description = without_contacts(content.html or "") if text(content) else None
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description,
        location_raw="; ".join(p for p in places if p) or None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".wb-section-positions #items")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = []
    for row in box.css("div.position-container"):
        a = row.css_first("a.position-title")
        if a is None:
            raise ParseError("vacancy row without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        wifi = row.css_first(".position-name .fa-wifi")
        mode = text(wifi.parent).lower() if wifi else ""
        jobs.append(ParsedJob(
            job_id(url), url, text(a),
            location_raw=text(row.css_first("span.location")) or None,
            department=text(row.css_first("span.department")) or None,
            workplace={"on-site": "onsite", "hybrid": "hybrid", "remote": "remote"}.get(mode),
        ))
    if not jobs and box.css_first("a[href*='/jobs/']"):
        raise ParseError("job links in unknown layout")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
