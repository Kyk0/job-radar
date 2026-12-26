"""Parser for career.grindeks.com (WordPress, Oxygen builder)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+371[\s-]*)?\b[26]\d{3}[\s-]?\d{4}\b|\+\d[\d\s()-]{7,}\d")


def job_id(url: str) -> str:
    m = re.fullmatch(r"/job/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css("script[type='application/ld+json']"):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def salary(value: str) -> dict:
    value_l = value.lower()
    if "eur" not in value_l and "€" not in value_l:
        return {}
    # "2 300" and "10,50" are both possible spellings
    cleaned = re.sub(r"(?<=\d)\s(?=\d{3}\b)", "", value_l)
    nums = [float(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", cleaned)][:2]
    if not nums:
        return {}
    low, high = nums[0], nums[-1]
    if len(nums) == 1 and re.search(r"\b(līdz|up to)\b", value_l):
        low = None
    elif len(nums) == 1 and re.search(r"\b(no|from)\b", value_l):
        high = None
    period = None
    if re.search(r"(/\s*h\b|\bh\b|stund|hour)", value_l):
        period = "hour"
    elif re.search(r"mēn|month", value_l) or nums[0] >= 300:
        period = "month"
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR", "salary_period": period}


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("h1"))
    content = tree.css_first(".oxy-stock-content-styles")
    if not title or content is None:
        raise ParseError("no job title or text container")
    description = None
    # many adverts are a single image: those have no description
    if text(content):
        description = PHONE.sub("", EMAIL.sub("", content.html))
    data = posting(tree)
    location = text(tree.css_first("h1 ~ div .Global_Table_Location_Column"))
    pay = {}
    for block in tree.css("[data-id^='div_block-174-']"):
        if "atalgojums" in text(block).lower() or "salary" in text(block).lower():
            pay = salary(text(block.css_first(".Open_Post_Text_Typography")))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, description_html=description,
        location_raw=location or None, published_at=parse_date(data.get("datePosted")), **pay,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    heading = tree.css_first(".Global_Table_Headline")
    box = heading.parent.css_first(".oxy-dynamic-list") if heading else None
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("a[href*='/job/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        location = re.sub(r"\s+,", ",", text(a.css_first(".Global_Table_Location_Column")))
        title = text(a.css_first(".Global_Table_Title_Column"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[url] = ParsedJob(job_id(url), url, title, location_raw=location or None)
    if not jobs and box.css_first("a[href]"):
        raise ParseError("list has links but no job links")
    next_urls = [(urljoin(ctx.url, a.attributes.get("href") or ""), "page")
                 for a in heading.parent.css(".oxy-repeater-pages a[href]")]
    next_urls = list(dict.fromkeys(next_urls)) + [(url, "detail") for url in jobs]
    return ParseResult(list(jobs.values()), next_urls=next_urls)
