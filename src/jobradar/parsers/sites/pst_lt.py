"""Parser for the PST Group (Panevėžio statybos trestas) career site."""
import html
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, number, parse_date

VERSION = "1"

# phone numbers and e-mails of contact persons
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|(?:\+\s?370|\b8[\s(-]{0,2}6)[\d\s()-]{6,}\d")


def clean(value: str) -> str:
    return " ".join(value.split())


def is_own(url: str) -> bool:
    return urlsplit(url).netloc.removeprefix("www.") == "pst.lt"


def job_id(url: str) -> str:
    """Slug of an own page; for ads hosted on a job board, the last path part (its ad number)."""
    path = urlsplit(url).path.rstrip("/")
    if is_own(url):
        m = re.fullmatch(r"/(?:\w\w/)?(?:karjera|career)/([^/]+)", path)
        if not m:
            raise ParseError(f"no job id in {url}")
        return m.group(1)
    slug = path.rsplit("/", 1)[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("section.vacancies")
    if box is None:
        raise ParseError("no vacancy section")
    jobs, details, seen = [], [], set()
    for a in box.css("a.grouped-links__link--vacancy[href]"):
        url = urljoin(ctx.url, (a.attributes.get("href") or "").strip())
        # the "recommend a friend" card uses the same classes as the jobs
        if "/rekomenduok" in url or not url.startswith("http"):
            continue
        if is_own(url) and not re.search(r"/(?:karjera|career)/[^/?#]+", url):
            continue
        title_node = a.css_first("h3")
        title = clean(title_node.text()) if title_node else ""
        if not title or url in seen:
            continue
        seen.add(url)
        jobs.append(ParsedJob(job_id(url), url, title))
        details.append((url, "detail"))
    return ParseResult(jobs, next_urls=details)


def section_text(article, heading: str) -> str:
    """Text lines between the given heading and the next non-empty heading."""
    lines, inside = [], False
    for node in article.iter():
        value = node.text(separator=" ").strip()
        if not value:
            continue
        label = clean(value).lower()
        if node.tag in ("h1", "h2", "h3", "h4") or label.rstrip(":") == heading:
            inside = label.startswith(heading)
            if inside:
                value = value[len(heading):].lstrip(" :")
        if inside and value:
            lines.append(value)
    return "\n".join(lines)


def salary(value: str) -> dict:
    m = re.search(r"(\d[\d \xa0]*(?:[.,]\d+)?)(?:\s*[-–]\s*(\d[\d \xa0]*(?:[.,]\d+)?))?\s*(?:€|Eur)", value, re.I)
    if not m:
        return {}
    low, high = (number(re.sub(r"\s", "", g).replace(",", ".")) if g else None for g in m.groups())
    before = value[:m.start()].lower()
    if high is None and re.search(r"\biki\b", before):
        low, high = None, low
    elif high is None and not re.search(r"\bnuo\b", before):
        high = low
    period = "hour" if re.search(r"/\s*val", value) else "month" if re.search(r"mėn", value) else None
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR", "salary_period": period}


def parse_external(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    """Ads hosted on a job board: rely only on the standard schema.org JobPosting data."""
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                title = clean(html.unescape(str(item.get("title") or "")))
                description = CONTACT.sub("", str(item.get("description") or ""))
                if title and description:
                    return ParseResult([ParsedJob(
                        external_id=job_id(ctx.url), url=ctx.url, title=title,
                        description_html=description,
                        published_at=parse_date(item.get("datePosted")),
                    )], complete=False)
    raise ParseError("no JobPosting data on the external ad")


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    if not is_own(ctx.url):
        return parse_external(tree, ctx)
    title = tree.css_first("h1.position__title")
    article = tree.css_first("article.position__text")
    if title is None or article is None:
        raise ParseError("no job title or text")
    # drop whole lines with contacts, so that the person's name goes too
    parts = re.split(r"(<br\s*/?>|</?(?:p|li|ul|ol|div|h\d)\b[^>]*>)", article.html)
    description = "".join(
        "" if not p.startswith("<") and CONTACT.search(p.replace("&nbsp;", " ")) else p for p in parts)
    description = CONTACT.sub("", description)
    place = clean(CONTACT.sub("", section_text(article, "darbo vieta"))).rstrip(".")
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=clean(title.text()),
        description_html=description, location_raw=place or None,
        **salary(section_text(article, "atlyginimas")),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
