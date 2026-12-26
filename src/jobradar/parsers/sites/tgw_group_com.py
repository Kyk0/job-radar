"""Parser for the TGW Logistics Group career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

JOB_PATH = re.compile(r"/jobs/detail/([^/?#]+)")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def clean(value: str) -> str:
    return " ".join(value.split())


def text(node: LexborNode | None) -> str:
    return clean(node.text(separator=" ")) if node else ""


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.tx_rmtgwjobs div.jobList")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    country = ""
    for node in box.traverse():
        classes = (node.attributes.get("class") or "").split()
        if "countryHeader" in classes:
            country = text(node)
        if node.tag != "a" or "jobItem" not in classes:
            continue
        url = urljoin(ctx.url, node.attributes.get("href") or "")
        key = job_id(url)
        parts = [text(p) for p in node.css(".jobListPart")]
        parts += [""] * (4 - len(parts))
        location = parts[1]
        if country and country not in location:
            location = f"{location}, {country}" if location else country
        if key in jobs:  # the same job can be listed under several countries
            old = jobs[key].location_raw or ""
            if location and location not in old:
                jobs[key].location_raw = f"{old}; {location}" if old else location
            continue
        title = clean(node.attributes.get("title") or "") or parts[0]
        jobs[key] = ParsedJob(key, url, title, location_raw=location or None,
                              department=parts[2] or None)
    if not jobs and box.css_first("a[href*='/jobs/detail/']"):
        raise ParseError("job links with unknown markup")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css("script[type='application/ld+json']"):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("section.modRmtgwjobsJobsdetail")
    if box is None:
        raise ParseError("no job section")
    data = posting(tree)

    # icon number tells what each info field is: 1 hours, 2 category, 3 location, 4 level
    info: dict[str, str] = {}
    for item in box.css("div.jobInformation"):
        img = item.css_first("img")
        span = item.css_first("span")
        m = re.search(r"jobicon-(\d+)", (img.attributes.get("src") or "") if img else "")
        if m and span:
            lines = span.text(separator="\n") if m.group(1) == "3" else text(span)
            info[m.group(1)] = "; ".join(clean(x) for x in lines.split("\n") if clean(x))

    heading = box.css_first("section.modText h2")
    if heading:
        for extra in heading.css(".jobs-mwd"):
            extra.decompose()
    title = text(heading) or clean(data.get("title") or "")
    if not title:
        raise ParseError("no job title")

    chunks = []
    for block in box.css("section.modText .col-12"):
        for extra in block.css("h2, .modJobInformation, script, form, img"):
            extra.decompose()
        if text(block):
            chunk = block.inner_html or ""
            chunk = re.sub(r"<a\b[^>]*(?:mailto|tel):[^>]*>.*?</a>", "", chunk, flags=re.S)
            chunks.append(re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", chunk).strip())

    # e.g. "minimum gross basic salary ... per year is 48.546 Euro"
    pay = {}
    plain = clean(LexborHTMLParser("\n".join(chunks)).text(separator=" "))
    m = re.search(r"minimum (?:gross )?(?:basic )?salary[^€]{0,120}?per (year|month)\D{0,20}?"
                  r"(\d{1,3}(?:[.,]\d{3})+|\d{3,6})(?:[.,]\d{2})?\s*(?:gross\s*)?(?:Euro|EUR|€)", plain, re.I)
    if m:
        pay = {"salary_min": float(re.sub(r"[.,]", "", m.group(2))),
               "salary_currency": "EUR", "salary_period": m.group(1).lower()}

    return ParseResult([ParsedJob(
        **pay,
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="\n".join(chunks) or None,
        location_raw=info.get("3") or None,
        department=info.get("2") or None,
        employment_type=info.get("1") or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
