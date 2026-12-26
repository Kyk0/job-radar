"""Parser for karriere.ratiodata.de."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def job_id(url: str) -> str:
    values = parse_qs(urlsplit(url).query).get("vacancieid")
    if not values:
        raise ParseError(f"no job id in {url}")
    return values[0]


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def sidebar(tree: LexborHTMLParser) -> dict[str, list[str]]:
    """The values are bare text nodes (split by <br>) following each heading."""
    box = tree.css_first(".js-sticky-widget") or tree.css_first(".page_job_seitenleiste_container")
    fields: dict[str, list[str]] = {}
    key = None
    for node in box.iter(include_text=True) if box else []:
        if node.tag == "h3":
            key = text(node).upper()
        elif node.tag == "-text" and key:
            value = " ".join(node.text().split())
            if value:
                fields.setdefault(key, []).append(value)
    return fields


def description(column: LexborNode) -> str | None:
    """Everything after the mobile sidebar; before it is only the general 'WIR SIND' text."""
    nodes = list(column.iter(include_text=True))
    for i, node in enumerate(nodes):
        if "page_job_seitenleiste_container" in (node.attributes.get("class") or ""):
            body = nodes[i + 1:]
            break
    else:
        raise ParseError("job text boundary missing")
    if not any(n.text().strip() for n in body):
        return None
    out = "".join(n.html or "" for n in body if n.tag != "-comment").strip()
    return EMAIL.sub("", out)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = tree.css_first("h1.page_job_jobtitelheadline")
    if title is None or title.parent is None:
        raise ParseError("no job on page")
    fields = sidebar(tree)
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=text(title),
        description_html=description(title.parent),
        location_raw=", ".join(fields.get("STANDORT", [])) or None,
        department=", ".join(fields.get("BEREICH", [])) or None,
        employment_type=", ".join(fields.get("VERTRAGSART", [])) or None,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.ausschreibungen_all_listitems")
    if box is None:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    for item in box.css("div.ausschreibungen_all_listitem"):
        link = item.css_first("a[href*='vacancieid=']")
        if link is None:
            raise ParseError("list item without job link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        group = item.parent
        headline = group.css_first(".bereichheadline") if group else None
        jobs.setdefault(url, ParsedJob(
            job_id(url), url, text(link),
            location_raw=text(item.css_first("div > div")) or None,
            department=text(headline) or None,
        ))
    count = text(tree.css_first(".offene_stellen_count h1"))
    return ParseResult(
        list(jobs.values()),
        next_urls=[(url, "detail") for url in jobs],
        expected_count=int(count) if count.isdigit() else None,
    )
