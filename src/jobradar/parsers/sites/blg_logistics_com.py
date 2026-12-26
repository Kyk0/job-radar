"""Parser for the BLG Logistics career site (TYPO3 + Solr result list)."""
import re
from urllib.parse import urldefrag, urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|(?:\+49|\b0\d{2,4})[\d\s/()-]{5,}\d|\b(?:Herrn?|Frau)\s+[A-ZÄÖÜ]")


def job_id(url: str) -> str:
    m = re.search(r"/stellenangebote/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    slug = m.group(1)
    number = re.search(r"-(\d+)$", slug)
    return number.group(1) if number else slug


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    hero = tree.css_first(".jobdetailpage__hero__content")
    main = tree.css_first(".jobdetailpage__main .col-md-7")
    title = text(hero.css_first("h1")) if hero else ""
    if main is None or not title:
        raise ParseError("no job page content")
    # the apply box and the side column name a contact person
    for node in main.css(".jobdetailpage__main__applybox, form, script, style"):
        node.decompose()
    for node in main.css("p, li"):
        if CONTACT.search(node.text(separator=" ")) or node.css_first("a[href^='mailto:'], a[href^='tel:']"):
            node.decompose()
    description = main.inner_html.strip() if text(main) else None

    location = None
    m = re.search(r"\bStandort(?:e|en)?\b\s*(.+)", text(hero.css_first("h2")))
    if m:
        location = re.sub(r"^(?:in|bei)\s+", "", m.group(1)).strip() or None
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description, location_raw=location,
    )], complete=False)


def parse_list(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("#facettedList")
    if box is None:
        raise ParseError("no job list container")
    jobs = {}
    for a in box.css("article a.search-result-job[href*='/stellenangebote/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        fields = {}
        for p in a.css(".search-result-job__icon p"):
            icon = p.css_first("i")
            classes = (icon.attributes.get("class") or "") if icon else ""
            for key, name in (("fa-briefcase", "department"), ("fa-user", "employment_type"),
                              ("fa-map-marker", "location_raw")):
                if key in classes:
                    fields[name] = text(p) or None
        title = text(a.css_first(".search-result-job__title"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[url] = ParsedJob(job_id(url), url, title, **fields)

    counter = re.search(r"von\s+(\d+)", text(tree.css_first(".auwSearch__resultsCounter")))
    total = int(counter.group(1)) if counter else None
    if not jobs:
        says_none = re.search(r"(?i)keine\s+(?:\w+\s+)?(?:Ergebnisse|Treffer|Stellen)", text(box))
        if total != 0 and not says_none:
            raise ParseError("no jobs found and the page does not say there are none")

    pages = []
    for a in box.css(".pagination a.page-link[href]"):
        url = urldefrag(urljoin(ctx.url, a.attributes.get("href") or ""))[0]
        # links without an offset lead back to the first page
        if re.search(r"(?:%5Bo%5D|\[o\])=[1-9]", url) and url != urldefrag(ctx.url)[0] and url not in pages:
            pages.append(url)

    result = list(jobs.values())
    next_urls = [(u, "page") for u in pages] + [(j.url, "detail") for j in result]
    complete = ctx.page_type == "listing" and not pages and (total is None or total <= len(result))
    return ParseResult(result, complete=complete, next_urls=next_urls, expected_count=total)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
