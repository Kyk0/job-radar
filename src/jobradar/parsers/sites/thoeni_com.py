"""Parser for jobs.thoeni.com (eRecruiter career site)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/Job/(\d+)(?:[/?#]|$)", url, re.I)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            # strict=False: the description contains raw newlines
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def facts(tree: LexborHTMLParser) -> dict[str, str]:
    out = {}
    for box in tree.css(".jobAdFactInner"):
        label = text(box.css_first("strong"))
        if label:
            out[label.lower()] = text(box)[len(label):].strip()
    return out


def pick(found: dict[str, str], *labels: str) -> str | None:
    return next((found[k] for k in labels if found.get(k)), None)


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    data = posting(tree)
    title = text(tree.css_first(".jobAdTitle h1")) or html_text(data.get("title"))
    if not title:
        raise ParseError("no job title")
    content = tree.css_first(".jobAdContent")
    description = None
    if content is not None:
        blocks = [b.html for b in content.css(".jobBlock") if text(b)]
        description = "\n".join(blocks) or None
    if description is None:
        description = data.get("description") or None
    if description:
        description = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+|\+\d[\d /()-]{6,}\d", "", description)

    found = facts(tree)
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, description_html=description,
        location_raw=pick(found, "dienstort", "sede di lavoro", "luogo di lavoro", "location", "place of work"),
        employment_type=pick(found, "arbeitszeit", "orario di lavoro", "working hours", "working time"),
        published_at=parse_date(data.get("datePosted")),
    )
    # e.g. "Mindestbezug (brutto p.M.): ab EUR 3.009,80"
    plain = text(LexborHTMLParser(description).body) if description else ""
    m = re.search(r"brutto p\.\s?M\..{0,20}?(?:EUR|€)\s*(\d{1,3}(?:\.\d{3})*(?:,\d{2})?)", plain)
    if m:
        job.salary_min = float(m.group(1).replace(".", "").replace(",", "."))
        job.salary_currency = "EUR"
        job.salary_period = "month"
    return ParseResult([job], complete=False)


def html_text(value: str | None) -> str:
    return text(LexborHTMLParser(value).body) if value else ""


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    table = tree.css_first("table#jobs-list")
    if table is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for row in table.css("tr"):
        a = row.css_first(".job-title a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        jobs[job_id(url)] = ParsedJob(
            job_id(url), url, text(a),
            location_raw=text(row.css_first(".td-location")) or None,
            published_at=date_de(text(row.css_first(".td-date"))),
        )
    return ParseResult(list(jobs.values()), next_urls=[(j.url, "detail") for j in jobs.values()])


def date_de(value: str):
    """dd.mm.yyyy to a date."""
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", value)
    return parse_date(f"{m[3]}-{m[2]:0>2}-{m[1]:0>2}") if m else None
