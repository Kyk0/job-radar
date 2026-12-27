"""Franziskuswerk Schönbrunn career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|(?:\+49|\b0\d{2,5})[\s/()–-]*\d{3,}")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str | None:
    parts = urlsplit(url)
    m = re.fullmatch(r"/stellenanzeigen/([^/]+)/?", parts.path)
    host = (parts.hostname or "").removeprefix("www.")
    return m.group(1) if m and host == "franziskuswerk.de" else None


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext, body: bytes) -> ParseResult:
    box = tree.css_first("div.facetwp-template")
    if box is None:
        raise ParseError("no job list")
    # The table holds all jobs at once; its paging happens in the browser.
    jobs = {}
    for row in box.css("tr.post-row"):
        cells = row.css("td")
        a = row.css_first("td a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        slug = job_id(url)
        if not slug or not text(a):
            continue
        # columns: title, department, location, working time, reference number
        values = [text(c) or None for c in cells[1:]] + [None] * 4
        jobs[slug] = ParsedJob(slug, url, text(a), department=values[0], location_raw=values[1],
                               employment_type=values[2], requisition_id=values[3])
    if not jobs and box.css_first("table.posts-data-table") is None:
        if not re.search(rb'"total_rows":\s*0\b', body):
            raise ParseError("job table missing")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def facts(content: LexborNode) -> dict[str, str]:
    """The "Auf einen Blick" box: label column followed by value column."""
    out = {}
    for label in content.css("div.col-sm-3.fw-bold"):
        value = label.next
        while value is not None and value.tag != "div":
            value = value.next
        if value is not None:
            out[text(label)] = text(value)
    return out


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.type-stellenanzeigen")
    content = article.css_first("div.entry-content") if article else None
    title = text(article.css_first("h1")) if article else ""
    slug = job_id(ctx.url)
    if content is None or not title or not slug:
        raise ParseError("not a job page")
    info = facts(content)
    ref = None
    for p in article.css("div.entry-header p"):
        if re.fullmatch(r"\d{4}-\d+", text(p)):
            ref = text(p)
    # contact person, apply buttons, address and share links
    for node in content.css("div.job-share, div.row.justify-content-sm-center, script, style, form, img"):
        node.decompose()
    for node in content.css("div.col-sm-12.text-center"):
        node.decompose()
    for node in content.css("p, li, h2, h3, h4"):
        if CONTACT.search(text(node)) or node.css_first("a[href^='mailto:'], a[href^='tel:']"):
            node.decompose()
    return ParseResult([ParsedJob(
        slug, ctx.url, title, description_html=content.html,
        location_raw=info.get("Ort") or None, department=info.get("Einsatzbereich") or None,
        employment_type=info.get("Vollzeit/Teilzeit") or None, requisition_id=ref,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx, body)
