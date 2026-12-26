"""Parser for the Mego (LV) career site, https://mego.lv/darbs/"""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def job_id(url: str) -> str:
    m = re.fullmatch(r"/darbs/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def location(nodes: list[LexborNode]) -> str | None:
    # the other line is the closing date ("Beidzas: ..."), which is not a publication date
    for node in nodes:
        value = text(node)
        if value and not value.startswith("Beidzas"):
            return value
    return None


def add_salary(job: ParsedJob, money: str, body: str = "") -> None:
    found = re.findall(r"\d+(?:[.,]\d+)?", re.sub(r"(?<=\d)\s(?=\d{3})", "", money))
    if not found or "€" not in money and "EUR" not in money:
        return
    values = [float(v.replace(",", ".")) for v in found[:2]]
    if not min(values):
        return
    job.salary_min, job.salary_max = min(values), max(values)
    job.salary_currency = "EUR"
    # the amount has no unit; small figures are hourly rates on this site
    if max(values) < 50 or "stundā" in money:
        job.salary_period = "hour"
    elif "mēnesī" in money or "mēnesī" in body:
        job.salary_period = "month"


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        box = tree.css_first("main .vacancy")
        content = box.css_first(".content") if box else None
        info = box.css_first(".info") if box else None
        if content is None or info is None:
            raise ParseError("no vacancy block")
        title = text(info.css_first("h1, h2"))
        if not title:
            raise ParseError("no job title")
        job = ParsedJob(job_id(ctx.url), ctx.url, title,
                        location_raw=location(info.css("p")),
                        description_html=content.html if text(content) else None)
        add_salary(job, text(info.css_first(".money")), text(content))
        return ParseResult([job], complete=False)

    container = tree.css_first("div.vacancies")
    if container is None:
        raise ParseError("no vacancy list")
    jobs = {}
    for a in container.css("a.card[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first("h6"))
        if not title:
            raise ParseError(f"no title for {url}")
        job = ParsedJob(job_id(url), url, title, location_raw=location(a.css(".info p")))
        add_salary(job, text(a.css_first(".money")))
        jobs[job.external_id] = job
    return ParseResult(list(jobs.values()), next_urls=[(j.url, "detail") for j in jobs.values()])
