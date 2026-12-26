"""Parser for the Nippon Steel Slovakia career site."""
import re
from datetime import UTC, datetime
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/pozicia/(\d+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def sk_date(value: str) -> datetime | None:
    # Slovak dates are day.month.year
    m = re.search(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})", value)
    if not m:
        return None
    try:
        return datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=UTC)
    except ValueError:
        return None


def scrub(html: str) -> str:
    # drop e-mail addresses and phone numbers of contact persons
    html = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", html)
    return re.sub(r"(\+421|\b0\d{2,3})([ /-]?\d{2,4}){2,4}\b", "", html)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.job-recruitment-job")
    if box is None:
        raise ParseError("no job detail")
    title = re.sub(r"^\s*Position\s*/\s*Pozícia\s*:\s*", "", text(box.css_first("h3")))
    if not title:
        raise ParseError("no job title")

    # sections are flat: an h4 heading followed by its paragraphs and lists
    parts: list[str] = []
    fields: dict[str, str] = {}
    heading = ""
    for node in box.iter():
        classes = node.attributes.get("class") or ""
        if node.tag in ("h3", "a") or "apply-for-job" in classes or "xtl-content" in classes:
            continue
        if node.tag == "h4":
            heading = text(node).lower()
        elif heading:
            fields[heading] = f"{fields.get(heading, '')} {text(node)}".strip()
        if "open date" not in heading and "kontakt" not in heading and "contact" not in heading:
            parts.append(node.html or "")

    def field(key: str) -> str:
        return next((v for k, v in fields.items() if key in k), "")

    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=scrub("".join(parts)) or None,
        location_raw=field("place of work") or None,
        published_at=sk_date(field("open date")),
    )
    salary = field("proposed salary")
    m = re.search(r"(\d[\d \u00a0]*(?:,\d+)?)\s*(?:€|EUR)\s*(mesačne|hodinu|hodinov|ročne)?", salary)
    if m:
        job.salary_min = float(re.sub(r"\s", "", m[1]).replace(",", "."))
        job.salary_currency = "EUR"
        job.salary_period = {"mesačne": "month", "hodinu": "hour", "hodinov": "hour",
                             "ročne": "year"}.get(m[2])
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    boxes = tree.css("div.job-recruitment-positions")
    if not boxes:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    # the page has several lists (open jobs, applicant database) which may overlap
    for box in boxes:
        for li in box.css("li"):
            a = li.css_first("a[href*='/pozicia/']")
            if a is None:
                continue
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            key = job_id(url)
            if key not in jobs:
                jobs[key] = ParsedJob(key, url, text(a), published_at=sk_date(
                    text(li).replace(text(a), "")))
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
