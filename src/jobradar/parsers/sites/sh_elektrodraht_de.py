"""Parser for the career site of Schwering & Hasse Elektrodraht (sh-wire.de)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# Headings that open the parts after the job text (contact, company benefits, other jobs).
END = re.compile(r"Ansprechpartner|Ansprechperson|Benefits|Weitere |Kontakt", re.I)
# Paragraphs that may carry personal contact data.
CONTACT = re.compile(r"@|\(at\)|\+49|\b0\d{3,5}\s*[-/ ]\s*\d{2,}|\b(Herrn?|Frau)\s+[A-ZÄÖÜ]|Ansprechp")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if not parts:
        raise ParseError(f"no job id in {url}")
    return parts[-1]


def description(content: LexborNode) -> str:
    out: list[str] = []
    for frame in content.css("div.frame-type-textmedia"):
        heading = text(frame.css_first(".headline-wrap .headline"))
        if END.search(heading):
            break
        if frame.css_first("a[href^='tel:'], a[href^='mailto:'], a[data-mailto-token]"):
            # a contact box inside the job text: keep only the paragraphs without contact data
            for link in frame.css("a[href^='tel:'], a[href^='mailto:'], a[data-mailto-token]"):
                link.decompose()
        body = frame.css_first(".ce-bodytext")
        if body is None:
            continue
        for node in body.css("p, li"):
            if CONTACT.search(text(node)):
                node.decompose()
        if not text(body):
            continue
        sub = frame.css_first(".headline-wrap h2, .headline-wrap h3, .headline-wrap h4")
        if sub is not None:
            out.append(sub.html or "")
        out.append(body.html or "")
    return "\n".join(out)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div#content")
    h1 = content.css_first("h1") if content else None
    if content is None or h1 is None:
        raise ParseError("no job page content")
    title = text(h1)
    apprentice = "/ausbildung/" in urlsplit(ctx.url).path
    # apprenticeship pages show "Ausbildung" only above the heading; the list has it in the title
    kicker = content.css_first(".headline small")
    if apprentice and "Ausbildung" in text(kicker) and not title.startswith("Ausbildung"):
        title = f"Ausbildung {title}"
    html = description(content)
    plain = LexborHTMLParser(html.replace("<br>", "\n")).text(separator="")
    place = re.search(r"(?:Ausbildungsort|Standort|Arbeitsort)\s*:[ \t\xa0]*([^\n|]+)", plain)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, description_html=html,
        location_raw=place.group(1).strip() if place else None,
        employment_type="Ausbildung" if apprentice else None,
    )], complete=False)


def cell(node: LexborNode) -> str:
    # drop the label repeated for the mobile layout
    for label in node.css(".show-mobile"):
        label.decompose()
    return text(node)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    table = tree.css_first("div.jobstable table")
    if table is None:
        raise ParseError("no job table")
    heads = [text(th) for th in table.css("th")]
    host = (urlsplit(ctx.url).hostname or "").removeprefix("www.")
    jobs: dict[str, ParsedJob] = {}
    for row in table.css("tbody tr"):
        a = row.css_first("a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if (urlsplit(url).hostname or "").removeprefix("www.") != host:
            continue
        if url.lower().split("?")[0].endswith((".pdf", ".jpg", ".png")):
            continue
        cols = dict(zip(heads, (cell(td) for td in row.css("td"))))
        jobs[url] = ParsedJob(job_id(url), url, text(a),
                              location_raw=cols.get("Standort") or None,
                              employment_type=cols.get("Vertragsart") or None)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
