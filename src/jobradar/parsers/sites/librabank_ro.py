"""Libra Internet Bank (RO) careers."""
import re
from datetime import UTC, datetime
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
MONTHS = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie",
          "iulie", "august", "septembrie", "octombrie", "noiembrie", "decembrie"]
JOB_URL = re.compile(r"/Cariere/[^/?#]+/(\d+)/?(?:[?#]|$)", re.I)
WORKPLACE = {"on-site": "onsite", "onsite": "onsite", "hibrid": "hybrid", "hybrid": "hybrid",
             "remote": "remote"}


def clean(value: str) -> str:
    return " ".join(value.split())


def job_id(url: str) -> str:
    m = JOB_URL.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def salary(value: str) -> dict:
    m = re.search(r"(?:min|intervalul de)\s+(\d[\d.,]*)\s*lei(?:\s+(brut|net))?\s+(?:max|si|și)\s+"
                  r"(\d[\d.,]*)\s*lei", value, re.I)
    if not m:
        return {}
    low, high = (float(re.sub(r"[.,]", "", m.group(i))) for i in (1, 3))
    return {"salary_min": low, "salary_max": high, "salary_currency": "RON", "salary_period": "month"}


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.jobListing")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for card in box.css("div.card"):
        a = card.css_first(".card-title a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, (a.attributes.get("href") or "").strip())
        title, location = clean(a.text()), None
        if " - " in title:  # the list appends " - <location>" to every title
            title, location = title.rsplit(" - ", 1)
        meta = [clean(n.text()) for n in card.css(".meta small")]
        dept = card.css_first(".meta .col-8 small")
        workplace = next((WORKPLACE[m.lower()] for m in meta if m.lower() in WORKPLACE), None)
        jobs[job_id(url)] = ParsedJob(
            job_id(url), url, title, location_raw=location, workplace=workplace,
            department=(clean(dept.text()) or None) if dept else None,
            **salary(" ".join(meta)))
    if not jobs and box.css_first("a[href*='/Cariere/']"):
        raise ParseError("job links found but no job cards")
    counts = [re.search(r"\((\d+)\)", n.text()) for n in box.css("#joblisting h2 span")]
    expected = sum(int(c.group(1)) for c in counts if c) if any(counts) else None
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found], expected_count=expected)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.jobDescription")
    title = box.css_first("h2.big-title") if box else None
    content = box.css_first("div.col-md-7") if box else None
    if title is None or content is None:
        raise ParseError("no job text")

    def field(icon: str) -> str:
        node = box.css_first(f".toolbar .{icon}")
        return clean(node.text(separator=" ").split(":", 1)[-1]) if node else ""

    published = None
    m = re.search(r"(\d{1,2})\s+(\w+)\s+(\d{4})", field("icon-date"))
    if m and m.group(2).lower() in MONTHS:
        try:
            published = datetime(int(m.group(3)), MONTHS.index(m.group(2).lower()) + 1,
                                 int(m.group(1)), tzinfo=UTC)
        except ValueError:
            pass
    for node in content.css(".video-container, video, script, style, form"):
        node.decompose()
    description = content.inner_html or ""
    # drop contact details, should an advert include any
    description = re.sub(r"(?:mailto:)?[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", description)
    description = re.sub(r"(?<!\d)(?:\+4\s?)?0[237]\d{2}[\s.-]?\d{3}[\s.-]?\d{3}(?!\d)", "", description)
    if not clean(content.text()):
        description = ""
    return ParseResult([ParsedJob(
        job_id(ctx.url), ctx.url, clean(title.text()),
        location_raw=field("icon-location") or None,
        workplace=WORKPLACE.get(field("icon-training").lower()),
        description_html=description.strip() or None,
        published_at=published, **salary(clean(content.text(separator=" "))),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
