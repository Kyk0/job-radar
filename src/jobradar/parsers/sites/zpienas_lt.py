"""Parser for the career pages of Žemaitijos pienas (zpienas.lt)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# salary digits are interleaved with invisible characters
INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u2060\ufeff]")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(\+370|\b8[\s-]?6)[\d\s()-]{6,}\d")


def text(node: LexborNode | None) -> str:
    if node is None:
        return ""
    return " ".join(INVISIBLE.sub("", node.text(separator=" ")).split())


def job_id(url: str) -> str:
    slug = urlsplit(url).path.strip("/").split("/")[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def card_fields(box: LexborNode) -> dict:
    """Location, salary from the info blocks of a list card or job page."""
    out = {}
    for span in box.css(".join-us-container-blocks > div > span"):
        value = text(span)
        if not value or value.lower().startswith("galioja"):  # expiry date, not publication
            continue
        if re.search(r"€|\bEur", value, re.I):
            out.update(salary(value))
        else:
            out.setdefault("location_raw", value)
    return out


def salary(value: str) -> dict:
    amount = r"(\d{1,2}[ \xa0]?\d{3}|\d+)(?:[.,](\d{1,2}))?"
    found = re.search(rf"{amount}(?:\s*[-–—]\s*{amount})?\s*(?:€|Eur)", value, re.I)
    if not found:
        return {}
    a, ac, b, bc = found.groups()
    low = float(re.sub(r"\s", "", a) + "." + (ac or "0"))
    high = float(re.sub(r"\s", "", b) + "." + (bc or "0")) if b else low
    out = {"salary_min": low, "salary_max": high, "salary_currency": "EUR"}
    before = value[:found.start()].strip().lower()
    if before.endswith("iki"):  # "up to"
        del out["salary_min"]
    elif before.endswith("nuo"):  # "from"
        del out["salary_max"]
    if re.search(r"mėn", value, re.I):
        out["salary_period"] = "month"
    elif re.search(r"val\.|/\s*val", value, re.I):
        out["salary_period"] = "hour"
    return out


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("main h1"))
    intro = tree.css_first("section.content-colls-section .mainbar")
    accords = tree.css_first("section.accords-section .accorditions-block")
    if not title or (intro is None and accords is None):
        raise ParseError("not a job page")
    fields = card_fields(intro) if intro is not None else {}
    parts = []
    for node in (intro, accords):
        if node is None:
            continue
        for junk in node.css(".join-us-container-blocks, form, script, style, #karjera, .join-us-more-action"):
            junk.decompose()
        parts.append(node.html)
    description = PHONE.sub("", EMAIL.sub("", INVISIBLE.sub("", "\n".join(parts))))
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=description, **fields)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.join-us-container")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("a.join-us-container-link[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first(".join-us-container-title"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[url] = ParsedJob(job_id(url), url, title, **card_fields(a))
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])
