"""Parser for the Doppstadt (DE) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"/karriere-detailseite/([^/?#]+)/?$")
CONTACT = re.compile(r"[\w.+-]+(@|\(at\))[\w-]+\.\w+|\bTel(\.|efon)|\bAnsprechpartner", re.I)


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("#lm_jobs.detail")
    column = box.css_first("div.col-sm-6") if box else None
    title = text(tree.css_first("main .intro-grey h2"))
    if column is None or not title:
        raise ParseError("no job text")
    location = None
    for h3 in box.css("h3"):
        if text(h3) == "Einsatzort":
            node = h3.next
            while node is not None and node.tag != "p":
                node = node.next
            if node is not None:
                lines = [" ".join(s.split()) for s in node.text(separator="\n").split("\n")]
                lines = [s for s in lines if s]
                if lines:
                    location = re.sub(r"^\d{5}\s+", "", lines[-1])
    for node in column.css("a.btn, script, style, form"):
        node.decompose()
    for node in column.css("p, li"):
        if CONTACT.search(node.text()):
            node.decompose()
    job = ParsedJob(job_id(ctx.url), ctx.url, title,
                    location_raw=location, description_html=column.html)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#lm-jobs-list table.p-datatable-table")
    if box is None:
        raise ParseError("no job table")
    headers = [text(th) for th in box.css("thead th")]
    jobs = {}
    for row in box.css("tbody tr"):
        cells = row.css("td")
        a = row.css_first("a[href*='/karriere-detailseite/']")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        values = {h: text(td) for h, td in zip(headers, cells)}
        jobs[url] = ParsedJob(
            job_id(url), url, text(a),
            location_raw=values.get("Standort") or None,
            department=values.get("Bereich") or None,
            employment_type=values.get("Anstellungsart") or None,
        )
    # An empty list is only believed when the table itself says so.
    if not jobs and box.css_first(".p-datatable-emptymessage") is None:
        raise ParseError("job table has no rows and no empty message")
    # The table pages in the browser, without URLs: further rows are not in this HTML.
    next_button = tree.css_first("#lm-jobs-list button.p-paginator-next")
    complete = next_button is None or "p-disabled" in (next_button.attributes.get("class") or "")
    found = list(jobs.values())
    return ParseResult(found, complete=complete, next_urls=[(j.url, "detail") for j in found])
