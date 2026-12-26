"""Parser for the HSE (Ireland) job search."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

SKIP_SECTIONS = ("informal enquir", "external link", "related files", "reference", "recruiter")
# personal contact data also appears inside the free text of adverts
CONTACT = re.compile(
    r"[\w.+-]+\s*@\s*[\w-]+\.\w+|(?<![\d,])(?:\+\s?353|00\s?353|\b0\d{1,2}\)?[\s-])[\s()-]*\d(?:[\s-]?\d){5,8}"
    r"|\b0[18]\d{7,8}\b|\benquir|\bcontact\s+(?:name|details|person|:|mr|ms|mrs|dr)\b|\b(?:tel|phone|mobile|e-?mail)\s*:"
    r"|name\s*(?:&|and)\s*title", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/jobs/job-search/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def clean_title(title: str) -> str:
    status = r"(?:amended|extended|re-?advertised)"
    return re.sub(rf"\s*[-–(]\s*{status}(?:\s*[/&]\s*{status})*\)?$", "", title, flags=re.I).strip()


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    heading = text(tree.css_first("[data-testid='hse-listing__title']"))
    m = re.search(r"([\d,]+)\s+results?", heading, re.I)
    total = int(m.group(1).replace(",", "")) if m else None
    jobs = []
    for item in tree.css("[data-testid='hse-listing__item']"):
        a = item.css_first("a[data-testid='hse-listing__link']")
        if a is None:
            raise ParseError("list item without a link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        fields = dict(t.split(": ", 1) for t in map(text, item.css("article > p")) if ": " in t)
        time = item.css_first("time")
        jobs.append(ParsedJob(
            job_id(url), url, clean_title(text(a)),
            location_raw=fields.get("County"), department=fields.get("Category"),
            published_at=parse_date(time.attributes.get("datetime")) if time else None))
    if not jobs and total != 0:
        # a page number past the end (the list shrank) renders this error instead of an empty list;
        # complete=False, as it looks the same as a temporary failure
        error = text(tree.css_first(".hse-error-message"))
        if ctx.page_type == "page" and "problem fetching jobs" in error:
            return ParseResult([], complete=False)
        raise ParseError("no job list")
    pages = [int(n) for a in tree.css(".hse-pagination-listing a[href]")
             for n in re.findall(r"[?&]page=(\d+)", a.attributes.get("href") or "")]
    last = max(pages, default=1)
    base = ctx.url.split("?")[0]
    next_urls = [(j.url, "detail") for j in jobs]
    next_urls += [(f"{base}?page={n}", "page") for n in range(2, last + 1)]
    return ParseResult(jobs, complete=last <= 1, next_urls=next_urls, expected_count=total)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = clean_title(text(tree.css_first("h1[data-testid='hse-page-title']")))
    column = tree.css_first("main .hse-grid-column-two-thirds")
    if not title or column is None:
        raise ParseError("no job text")
    sections: dict[str, list[LexborNode]] = {}
    name = ""
    for node in column.iter():
        classes = node.attributes.get("class") or ""
        if "warning-callout" in classes:
            continue
        # headings typed inside the advert carry data-block-key and do not start a section
        if node.tag == "h2" and "data-block-key" not in node.attributes:
            name = text(node).lower()
        else:
            sections.setdefault(name, []).append(node)

    def values(key: str) -> str | None:
        found = []
        for node in sections.get(key, []):
            found += [text(n) for n in node.css("li")] if node.tag == "ul" else [text(node)]
        return ", ".join(v for v in found if v) or None

    parts = []
    for key, nodes in sections.items():
        if key.startswith(SKIP_SECTIONS):
            continue
        kept = []
        for node in nodes:
            for inner in node.css("li, p, tr"):
                if inner != node and CONTACT.search(inner.text(separator=" ")):
                    inner.decompose()
            if text(node) and not CONTACT.search(node.text(separator=" ")):
                kept.append(node.html)
        if kept:
            parts.append(f"<h2>{key.capitalize()}</h2>" + "".join(kept))
    posted = text(tree.css_first("[data-testid='hse-article-pubished-date']"))
    updated = text(tree.css_first("[data-testid='hse-article-updated-date']"))
    return ParseResult([ParsedJob(
        job_id(ctx.url), ctx.url, title,
        description_html="".join(parts) or None,
        location_raw=values("county"), department=values("category"),
        employment_type=values("contract type"), requisition_id=values("reference"),
        published_at=parse_date(posted.partition(":")[2].strip()),
        updated_at=parse_date(updated.partition(":")[2].strip()),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
