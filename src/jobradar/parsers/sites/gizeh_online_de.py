import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"^/karriere/stellenangebote/([A-Za-z0-9_-]+)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"(?:\+49|\b0)\d[\d\s/()-]{6,}\d")


def clean(node) -> str:
    return " ".join(node.text().split()) if node is not None else ""


def workplace(text: str) -> str | None:
    low = text.lower()
    for key, value in (("hybrid", "hybrid"), ("remote", "remote"), ("vor ort", "onsite")):
        if key in low:
            return value
    return None


def parse_listing(tree, ctx: ParseContext) -> ParseResult:
    main = tree.css_first("main")
    heading = None
    if main is not None:
        heading = next((h for h in main.css("h2") if "stellenangebote" in clean(h).lower()), None)
    if heading is None:
        raise ParseError("job list heading not found")
    jobs = {}
    for link in main.css("a[href]"):
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        parts = urlsplit(url)
        match = JOB_PATH.match(parts.path)
        # the speculative application link has a query string
        if not match or parts.query or parts.netloc != urlsplit(ctx.url).netloc:
            continue
        title = (link.attributes.get("title") or "").strip()
        if not title:
            continue
        cells = link.css("div.flex.gap-4 > div")
        place = clean(cells[0]) if len(cells) == 2 else ""
        mode = clean(cells[-1]) if cells else ""
        jobs[match[1]] = ParsedJob(
            external_id=match[1], url=url, title=" ".join(title.split()),
            location_raw=place or None, workplace=workplace(mode))
    if not jobs:
        # an empty list is only trusted if the list box itself is still there and empty
        box = main.css_first("div.border-t.border-black")
        if box is None or clean(box):
            raise ParseError("job list not recognised")
    return ParseResult(jobs=list(jobs.values()),
                       next_urls=[(j.url, "detail") for j in jobs.values()])


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    title = tree.css_first("main h1")
    match = JOB_PATH.match(urlsplit(ctx.url).path)
    if title is None or not match:
        raise ParseError("not a job page")
    header = title.parent
    column = header.parent
    job = ParsedJob(external_id=match[1], url=ctx.url, title=clean(title))

    line = clean(header.css_first("h1 + div"))
    if line:
        place, sep, mode = line.rpartition(":")
        if not sep:
            place, mode = line, ""
        job.location_raw = place.strip() or None
        job.workplace = workplace(mode)

    sections = []
    for section in column.iter():
        if section.css_first("h1") is not None:
            continue
        for node in section.css("p, li"):
            text = node.text()
            if EMAIL.search(text) or PHONE.search(text):
                node.decompose()
        html = re.sub(r' class="[^"]*"', "", section.html)
        sections.append(PHONE.sub("", EMAIL.sub("", html)))
    job.description_html = "".join(sections) or None

    # apprenticeship pay is stated in the running text
    pay = re.search(r"(\d{1,3}(?:\.\d{3})*(?:,\d{2})?)\s*(?:€|Euro|EUR)\s*brutto\s+monatlich",
                    " ".join(column.text().split()))
    if pay:
        amount = float(pay[1].replace(".", "").replace(",", "."))
        job.salary_min = job.salary_max = amount
        job.salary_currency = "EUR"
        job.salary_period = "month"
    return ParseResult(jobs=[job])


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", errors="replace"))
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
