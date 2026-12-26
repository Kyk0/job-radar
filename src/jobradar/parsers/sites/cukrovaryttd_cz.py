"""Parser for the career site of Tereos TTD (CZ)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    slug = urlsplit(url).path.strip("/").split("/")[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def scrub(html: str) -> str:
    """Drop e-mails and phone numbers that an advert may mention."""
    html = re.sub(r"<a\b[^>]*href=[\"'](?:mailto|tel):[^>]*>.*?</a>", "", html, flags=re.S | re.I)
    html = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", html)
    return re.sub(r"(?:\+420[\s\xa0]*)?(?<!\d)\d{3}(?:[\s\xa0]|&nbsp;)\d{3}(?:[\s\xa0]|&nbsp;)\d{3}(?!\d)", "", html)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    wrapper = tree.css_first("div.CareerDetail-wrapper")
    title = text(tree.css_first("div.CareerDetail-heading h1"))
    if wrapper is None or not title:
        raise ParseError("no job detail")
    location = None
    for item in wrapper.css("li.CareerDetail-item"):
        if text(item).startswith("Místo výkonu práce"):
            location = text(item).partition(":")[2].strip() or None
    # The footer (equal opportunity note) and the contact box are not part of the job text
    blocks = [n.html for n in wrapper.css("div.CareerDetail-content")]
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, location_raw=location,
        description_html=scrub("".join(blocks)) or None,
    )], complete=False)


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.Positions-content")
    if box is None:
        raise ParseError("no positions list")
    host = urlsplit(ctx.url).netloc.removeprefix("www.")
    jobs: dict[str, ParsedJob] = {}
    claimed = []
    for group in box.css("div.Positions-wrapper"):
        heading = text(group.css_first(".Positions-title h3"))
        count = re.search(r"\((\d+)\)", heading)
        if count:
            claimed.append(int(count.group(1)))
        for a in group.css("a.PositionsList-link"):
            url = urljoin(ctx.url, (a.attributes.get("href") or "").strip())
            if urlsplit(url).netloc.removeprefix("www.") != host:
                continue
            title = text(a.css_first(".PositionsList-name"))
            if not title:
                raise ParseError(f"no title for {url}")
            jobs[url] = ParsedJob(
                external_id=job_id(url), url=url, title=title,
                location_raw=text(a.css_first(".PositionsList-item--city")) or None,
                employment_type="Stáž" if heading.startswith("Stáže") else None,
            )
    # Links outside the expected markup would mean a redesign, not an empty list
    if not jobs and not box.css_first("ul.PositionsList") and box.css_first("a[href]"):
        raise ParseError("unknown list markup")
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs],
                       expected_count=sum(claimed) if claimed else None)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
