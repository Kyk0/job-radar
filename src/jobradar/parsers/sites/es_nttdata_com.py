"""NTT DATA career site (Salesforce community, saved after rendering)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

WORKPLACES = {"telework": "remote", "híbrido/flexible": "hybrid", "presencial 100%": "onsite"}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/s/offer/([A-Za-z0-9]{15,18})(?![A-Za-z0-9])", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def fields(row: LexborNode) -> dict[str, str]:
    """The '<b>Label: </b>value' lines of one list row."""
    out = {}
    for span in row.css("span.views-label"):
        label, _, value = text(span).partition(":")
        out[label.strip().lower()] = value.strip()
    return out


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    table = tree.css_first("table#tableData")
    if table is None:
        raise ParseError("no job table")
    count = re.search(r"\((\d+)\)", text(tree.css_first("p.resultados")))
    expected = int(count.group(1)) if count else None
    jobs = {}
    for row in table.css("div.views-row"):
        a = row.css_first(".views-field-title a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        info = fields(row)
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=text(a),
            location_raw=info.get("localización") or None,
            department=info.get("especialización") or None,
            workplace=WORKPLACES.get(info.get("modalidad de trabajo", "").lower()),
        )
    # an empty table without "(0)" means the list had not loaded yet
    if not jobs and expected != 0:
        raise ParseError("job table is empty")
    found = list(jobs.values())
    return ParseResult(
        found, expected_count=expected,
        complete=expected is None or len(found) >= expected,
        next_urls=[(j.url, "detail") for j in found],
    )


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first(".cFridaTitleOffer h1"))
    tabs = tree.css_first("div.cJobOfferFridaDetail div.slds-tabs_scoped")
    if not title or tabs is None:
        raise ParseError("no job title or text")
    labels = {text(a) for a in tabs.css("a[data-label]")}
    parts = []
    for box in tabs.css("div.slds-tabs_scoped__content, div.slds-tabs_default__content"):
        # each tab ends with a span that only repeats the tab name
        for child in list(box.iter()):
            if child.tag == "span" and text(child) in labels:
                child.decompose()
        if text(box):
            parts.append(box.inner_html.strip())
    description = EMAIL.sub("", "\n".join(parts))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
