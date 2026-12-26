"""Parser for the Discover Car Hire careers site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def job_id(url: str) -> str:
    m = re.fullmatch(r"(?:/[a-z]{2})?/careers/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("h1.CareersJobDetail-Title"))
    content = tree.css_first("div.CareersJobDetail-Description")
    if not title or content is None:
        raise ParseError("no job title or text")
    location = department = employment = None
    for item in tree.css(".CareersJobDetail-MetaItem"):
        # items look like "<icon> Label: value"; the employment type has an icon but no label
        value = re.sub(r"^\W+", "", text(item))
        label, sep, rest = value.partition(":")
        if sep and label.strip().lower() == "location":
            location = rest.strip() or None
        elif sep and label.strip().lower() == "team":
            department = rest.strip() or None
        elif re.search(r"\b(full|part)[- ]?time\b|intern|contract|temporary|freelance", value, re.I):
            employment = value
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=EMAIL.sub("", content.html or ""),
        location_raw=location, department=department, employment_type=employment,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("section.CareersJobListings")
    if box is None:
        raise ParseError("no job list section")
    jobs = []
    for a in box.css("a.CareersJobListings-Item"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first(".CareersJobListings-ItemTitle"))
        if not title:
            raise ParseError(f"no title for {url}")
        location = text(a.css_first(".CareersJobListings-ItemLocation")) or None
        jobs.append(ParsedJob(job_id(url), url, title, location_raw=location))
    # an empty result is trusted only if the page keeps the list or says so
    if (not jobs and box.css_first(".CareersJobListings-List") is None
            and not re.search(r"\bno (open|current|available)\b", text(box), re.I)):
        raise ParseError("no jobs and no job list")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
