"""Parser for the Kongsberg NanoAvionics career site."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/careers/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def salary(blocks: list[LexborNode]) -> dict:
    """Read the pay range from a line of the advert; empty if there is none."""
    number = r"(\d{1,3}(?:[ ,.]\d{3})+|\d{3,})"
    for block in blocks:
        for li in block.css("li, p"):
            line = " ".join(li.text().split())
            if not re.search(r"salary|gross", line, re.I):
                continue
            m = re.search(number + r"\D{0,12}?(?:to|-|–|—)\D{0,12}?" + number, line)
            single = None if m else re.search(number, line)
            if not m and not single:
                continue
            low, high = m.groups() if m else (single.group(1), None)
            found = {"salary_min": float(re.sub(r"\D", "", low))}
            if high:
                found["salary_max"] = float(re.sub(r"\D", "", high))
            for currency, pattern in (("EUR", r"eur|€"), ("USD", r"usd|\$"), ("GBP", r"gbp|£")):
                if re.search(pattern, line, re.I):
                    found["salary_currency"] = currency
                    break
            if re.search(r"month", line, re.I):
                found["salary_period"] = "month"
            elif re.search(r"year|annual|annum", line, re.I):
                found["salary_period"] = "year"
            return found
    return {}


def parse_detail(tree: LexborHTMLParser, body: bytes, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first(".single-career-title h1"))
    if not title:
        raise ParseError("no job title")
    specs = {}
    for li in tree.css(".single-career-v2-specs li"):
        specs[text(li.css_first("span")).lower()] = text(li.css_first("p")) or None
    for button in tree.css(".career-blue-block-apply"):
        button.decompose()
    # The intro paragraph sits beside the title, the rest in its own section.
    blocks = tree.css(".career-intro-right, .career-desc-wrap .desc-entry")
    if not blocks:
        raise ParseError("no job text")
    description = "".join(b.html for b in blocks if text(b))
    published = re.search(rb'"datePublished"\s*:\s*"([^"]+)"', body)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        location_raw=specs.get("location"), department=specs.get("department"),
        employment_type=specs.get("type"),
        published_at=parse_date(published.group(1).decode()) if published else None,
        **salary(blocks),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, body, ctx)
    box = tree.css_first(".careers-v2-jobs-departments")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    items = 0
    for department in box.css(".careers-v2-jobs-department"):
        name = text(department.css_first("h2")) or None
        for item in department.css(".careers-v2-positions-section-item"):
            items += 1
            link = item.css_first("a[href]")
            if link is None:
                raise ParseError("job without a link")
            url = urljoin(ctx.url, link.attributes.get("href") or "")
            info = [text(n) for n in item.css(".careers-v2-positions-section-item-text")]
            jobs.setdefault(url, ParsedJob(
                external_id=job_id(url), url=url,
                title=text(item.css_first(".careers-v2-positions-section-item-title")),
                department=name,
                location_raw=(info[0] or None) if info else None,
                employment_type=(info[1] or None) if len(info) > 1 else None,
            ))
    # Links to jobs that the loop did not recognise mean the markup has changed.
    if not items and box.css_first("a[href*='/careers/']"):
        raise ParseError("unknown job markup")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
