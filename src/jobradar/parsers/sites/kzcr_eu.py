"""Parser for the career site of Krajská zdravotní (kariera.kzcr.eu)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_PATH = re.compile(r"^/jobs/([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})/?$")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_detail(body: bytes, tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    uid = job_id(ctx.url)
    h1 = tree.css_first("main h1")
    if h1 is None or not text(h1):
        raise ParseError("no job title")

    # job text: the free text block plus the "we offer" / "we require" cards
    parts = []
    prose = tree.css_first("main div.prose")
    if prose is not None and text(prose):
        parts.append(prose.html)
    for card in tree.css('main div[data-slot="card"]'):
        heading = text(card.css_first('[data-slot="card-title"]'))
        content = card.css_first('[data-slot="card-content"] ul')
        if heading and heading != "Shrnutí pozice" and content is not None:
            parts.append(f"<h3>{heading}</h3>{content.html}")

    summary = {}
    for label in tree.css("main span.text-muted-foreground"):
        row = label.parent
        value = row.css_first("span.font-medium") if row else None
        summary[text(label).rstrip(":")] = text(value)

    # the publication date is only in the Next.js data; take it from this job's record
    published = None
    raw = body.decode("utf-8", "replace")
    record = re.search(
        r'\\"(?:published_at|created_at)\\":\\"([0-9T:.+\-Z]+)\\",\\"cv_required\\"'
        r'(?:(?!cv_required).)*?\\"id\\":\\"' + re.escape(uid) + r'\\"', raw, re.S)
    if record:
        published = parse_date(record.group(1))

    return ParseResult([ParsedJob(
        external_id=uid, url=ctx.url, title=text(h1),
        description_html="".join(parts) or None,
        location_raw=text(h1.parent.css_first("p")) or None,
        department=summary.get("Pracoviště") or None,
        employment_type=summary.get("Typ úvazku") or None,
        published_at=published,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(body, tree, ctx)

    cards = tree.css('[data-testid="job-card"]')
    heading = next((h for h in tree.css("main h1") if text(h) == "Volné pozice"), None)
    counter = re.search(r"Zobrazeno\s+(\d+)\s+pozic", text(heading.parent) if heading else "")
    # without cards, only an explicit zero counter means there are no jobs
    if not cards and not (counter and counter.group(1) == "0"):
        raise ParseError("no job list")

    jobs = {}
    for card in cards:
        a = card.css_first('a[href*="/jobs/"]')
        if a is None:
            raise ParseError("job card without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        paragraphs = a.parent.css("p")
        location = text(paragraphs[0]) if paragraphs else ""
        department = text(a.parent.css_first("p.text-sm"))
        badges = [text(b) for b in a.parent.css('[data-slot="badge"]')]
        types = [b for b in badges if "úvazek" in b.lower()]
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=text(a),
            location_raw=location or None, department=department or None,
            employment_type=", ".join(types) or None,
        )

    # "load more" is a script button with no URL, so the page may not hold every job
    more = any(text(b) == "Načíst více pozic" for b in tree.css("main button"))
    return ParseResult(list(jobs.values()), complete=not more,
                       next_urls=[(url, "detail") for url in jobs])
