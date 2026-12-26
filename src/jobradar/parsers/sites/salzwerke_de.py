"""Parser for the career site of Südwestdeutsche Salzwerke."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

CONTACT = re.compile(r"^(Ihre?n? |Dein(e)? )?(Ansprech|Kontakt|Fragen)", re.I)
PERSONAL = re.compile(r"Ansprechp|@|\bTel(\.|efon)", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/stellenangebote/detail/([^/?#]+?)(?:\.html)?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def strip_contacts(box: LexborNode) -> None:
    # The name often sits in the paragraphs after the "Ansprechpartner" label,
    # so drop everything from the label up to the reference number.
    for node in box.css("p, h2, h3, h4, h5"):
        if CONTACT.search(text(node)):
            sibling = node.next
            while sibling is not None and "Kennziffer" not in text(sibling):
                following = sibling.next
                sibling.decompose()
                sibling = following
            node.decompose()
            break
    for node in box.css("p, li"):
        if PERSONAL.search(text(node)):
            node.decompose()


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    show = tree.css_first("div.tx-nav-salzwerke-jobs-show")
    if show is None:
        raise ParseError("no job container")
    title = text(show.css_first("h1"))
    box = show.css_first("div.description")
    if not title or box is None:
        raise ParseError("no job title or text")
    ref = re.search(r"Kennziffer\s*:\s*(.+)$", text(box))
    strip_contacts(box)
    # JSON-LD is ignored: its address is the head office and its date changes daily.
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=box.html if text(box) else None,
        requisition_id=ref.group(1).strip() if ref else None,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    container = tree.css_first("div.tx-nav-salzwerke-jobs-list")
    if container is None:
        raise ParseError("no job list")
    jobs = []
    for item in container.css("div.job"):
        link = item.css_first("h4 a[href]")
        if link is None:
            raise ParseError("job without link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        fields = {}
        for p in item.css("p"):
            label, sep, value = text(p).partition(":")
            if sep:
                fields[label.strip()] = value.strip()
        jobs.append(ParsedJob(
            external_id=job_id(url), url=url, title=text(link),
            location_raw=fields.get("Standort") or None,
            employment_type=fields.get("Arbeitsumfang") or None,
        ))
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
