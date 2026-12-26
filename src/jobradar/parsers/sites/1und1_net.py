"""Parser for the 1&1 Versatel career site (Drupal)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"/karriere/stellenangebote/([^/]+)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("main h1"))
    if not title or tree.css_first("main [data-history-node-id]") is None:
        raise ParseError("not a job page")

    facts = {}
    for dt in tree.css("main dl dt"):
        dd = dt.next
        while dd is not None and dd.tag != "dd":
            dd = dd.next
        facts[text(dt).rstrip(":")] = text(dd) or None

    # The first column holds the advert; the second holds the contact person.
    description = None
    region = tree.css_first("main .section--7-5 .section__region")
    if region is not None:
        for link in region.css("a[href^='mailto:'], a[href^='tel:']"):
            link.decompose()
        description = EMAIL.sub("", region.html)

    kinds = [facts.get("Beschäftigungsart"), facts.get("Arbeitszeit")]
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description,
        location_raw=facts.get("Einsatzort"),
        department=facts.get("Aufgabenbereich"),
        employment_type=", ".join(k for k in kinds if k) or None,
        requisition_id=facts.get("Kennziffer"),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("main .job__overview")
    if box is None:
        raise ParseError("no job overview")
    jobs: dict[str, ParsedJob] = {}
    for a in box.css("a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if not JOB_PATH.search(urlsplit(url).path):
            continue
        title = text(a.css_first(".card__headline"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[url] = ParsedJob(job_id(url), url, title)

    # Drupal pager, if the list ever grows beyond one page.
    pages = dict.fromkeys(
        urljoin(ctx.url, a.attributes.get("href") or "")
        for a in box.css(".pager a[href], a[rel='next']")
    )
    next_urls = [(u, "page") for u in pages if u != ctx.url]
    next_urls += [(u, "detail") for u in jobs]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)
