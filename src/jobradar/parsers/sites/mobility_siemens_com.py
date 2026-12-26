"""Parser for the Siemens Mobility career site (Avature portal)."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PAY = re.compile(
    r"(?:pay|salary|compensation)[^$]{0,80}?\$\s?([\d,]+(?:\.\d+)?)\s*(?:-|–|—|to|and)\s*"
    r"\$\s?([\d,]+(?:\.\d+)?)\s*(annually|per year|per annum|hourly|per hour)?", re.I)


def job_id(url: str) -> str:
    m = re.search(r"/JobDetail/(?:[^?#]*/)?(\d+)/?(?:[?#]|$)", url) or re.search(r"[?&]jobId=(\d+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first(".section--details .section__header__text__title"))
    fields: dict[str, str] = {}
    for field in tree.css(".article__content__view__field"):
        label = field.css_first(".article__content__view__field__label")
        value = field.css_first(".article__content__view__field__value")
        if label and value:
            items = [text(li) for li in value.css("li")]
            fields.setdefault(text(label).lower(), "; ".join(items) if items else text(value))
    if not title or not fields:
        raise ParseError("no job on this page")

    parts, plain = [], []
    for article in tree.css(".section--details article.article--details"):
        classes = article.attributes.get("class") or ""
        # the first block is the fact table; the side columns hold embedded videos
        if re.search(r"regular-fields|article--col-", classes):
            continue
        for value in article.css(".article__content__view__field__value"):
            # video fields nest one value in another and have no text
            if text(value):
                parts.append(EMAIL.sub("", (value.inner_html or "").strip()))
                plain.append(text(value))

    location = fields.get("location(s)", "").replace(" - ", ", ")
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="\n".join(parts) or None,
        location_raw=location or None,
        department=fields.get("field of work") or None,
        employment_type=", ".join(v for v in (fields.get("job type"), fields.get("employment type")) if v) or None,
        requisition_id=fields.get("job id") or None,
        published_at=parse_date(fields.get("posted since")),
    )
    mode = fields.get("work mode", "").lower()
    if "hybrid" in mode:
        job.workplace = "hybrid"
    elif "office" in mode or "site only" in mode:
        job.workplace = "onsite"
    elif "remote" in mode:
        job.workplace = "remote"

    pay = PAY.search(" ".join(plain))
    currency = "USD" if "United States" in location else "CAD" if "Canada" in location else None
    if pay and currency:
        job.salary_min, job.salary_max = (float(pay.group(i).replace(",", "")) for i in (1, 2))
        job.salary_currency = currency
        unit = (pay.group(3) or "").lower()
        job.salary_period = "hour" if "hour" in unit else "year" if unit else None
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("section.section--search-jobs")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for article in box.css("article.article--result"):
        link = article.css_first(".article__header__text__title a[href]")
        if link is None:
            raise ParseError("job without link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        location = re.sub(r"\s+,", ",", text(article.css_first(".list-item-location")))
        jobs.append(ParsedJob(
            job_id(url), url, text(link), location_raw=location or None,
            department=text(article.css_first(".list-item-family")) or None,
        ))

    legend = text(box.css_first(".list-controls__text__legend"))
    if not jobs:
        content = text(box.css_first(".grid__item--main"))
        if not re.search(r"\b0 results|no results|no jobs|no (matching|open) ", content, re.I):
            raise ParseError("no jobs found and no empty-list message")

    pages = []
    for a in box.css(".list-controls__pagination a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if url != ctx.url and url not in pages:
            pages.append(url)

    total = re.search(r"\bof\s+([\d,]+)(?!\s*[\d,+])", legend)
    return ParseResult(
        jobs,
        complete=ctx.page_type == "listing" and not pages,
        next_urls=[(u, "page") for u in pages] + [(j.url, "detail") for j in jobs],
        company_name="Siemens Mobility",
        expected_count=int(total.group(1).replace(",", "")) if total else None,
    )
