"""Parser for the Displate career site (Webflow)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def job_id(url: str) -> str:
    m = re.fullmatch(r"/careers/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def workplace(location: str) -> str | None:
    value = location.lower()
    if "hybrid" in value:  # "on site or hybrid" counts as hybrid
        return "hybrid"
    if "remote" in value:
        return "remote"
    return "onsite" if re.search(r"on[ -]?site", value) else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first(".wp1--offer-title-wrapper .wd--title--64"))
    content = tree.css_first("div.wp1--content-right")  # the second one holds application tips
    if not title or content is None:
        raise ParseError("no job title or text")
    blocks = [
        block.html for block in content.css("div.wp1--content-block")
        if block.css_first(".w-dyn-list") is None  # company-wide benefits
    ]
    details = [text(n) for n in tree.css(".wp1--content__details .wd--title--18")]
    location = details[0] if details else ""
    teams = [text(n) for n in tree.css(".wp1--content__team .wd--title--18")]
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="".join(blocks),
        location_raw=location or None,
        workplace=workplace(location),
        department=next((t for t in teams if t), None),
        employment_type=details[1] if len(details) > 1 and details[1] else None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.wp1--jobs-wrapper")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}  # desktop and mobile sliders repeat the tiles
    host = urlsplit(ctx.url).netloc
    for a in box.css("a.wp1--job-tile[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        if parts.netloc != host or not parts.path.startswith("/careers/"):
            continue
        key = job_id(url)
        title = text(a.css_first(".wd--title--36--centered"))
        if not title:
            raise ParseError(f"no title for {url}")
        # location is the tile's last child; its class differs between sliders
        location_node = a.css_first(".wp1--job__name ~ div")
        location = text(location_node)
        jobs.setdefault(key, ParsedJob(
            external_id=key, url=url, title=title,
            location_raw=location or None,
            workplace=workplace(location),
            department=text(a.css_first(".wp1--job__tag")) or None,
        ))
    # Webflow renders .w-dyn-empty when a collection really has no items
    if not jobs and box.css_first(".w-dyn-empty") is None:
        raise ParseError("job tiles not recognised")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
