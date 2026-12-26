"""Parser for the Knaus Tabbert job portal (TYPO3)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def text(node) -> str:
    return " ".join(node.text().split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/(?:jobportal|job-portal)/([^/]+)/?$", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_list(tree, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.ktgjobs__jobs")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for item in box.css("div.jobs__job"):
        a = item.css_first("a[href]")
        title = text(item.css_first(".job__title"))
        if a is None or not title:
            raise ParseError("unexpected job entry")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        new = ParsedJob(
            job_id(url), url, title,
            location_raw=text(item.css_first(".informations__information--location")) or None,
            department=text(item.css_first(".informations__information--category")) or None,
            employment_type=text(item.css_first(".informations__information--type")) or None,
        )
        old = jobs.setdefault(new.external_id, new)
        # The same job page is listed once per site: merge the locations.
        if old is not new and new.location_raw:
            places = old.location_raw.split("; ") if old.location_raw else []
            if new.location_raw not in places:
                old.location_raw = "; ".join([*places, new.location_raw])
    if not jobs and box.css_first("a[href]"):
        raise ParseError("job list has links but no known entries")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    h1 = tree.css_first("div.page__content h1")
    column = tree.css_first("div.page__content div.l-2col-b2-66-33 > div.col-one")
    if h1 is None or column is None:
        raise ParseError("no job title or text column")
    heading = text(h1)
    title, location = heading, None
    m = re.match(r"(.+?)\s+(?:am|an den) Standort(?:en)?\s+(.+)$", heading)
    if m:
        title, location = m.group(1), m.group(2)
    apprentice = re.match(r"Ausbildung (?:zum|zur|als)(?: |/\S+ )", title)
    if apprentice:
        title = title[apprentice.end():]

    parts, own_text = [], False
    for block in column.css("div.module-headline-paragraph"):
        if block.css_first("h1") or not block.css_first("p, ul, ol, table"):
            continue
        parts.append(block.html)
        own_text = own_text or text(block.css_first("h2, h3")) != "Wer wir sind"
    # The company blurb alone is not a job text.
    description = EMAIL.sub("", "\n".join(parts)) if own_text else None

    job = ParsedJob(
        job_id(ctx.url), ctx.url, title, location_raw=location, description_html=description,
        employment_type="Ausbildung" if apprentice else None,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
