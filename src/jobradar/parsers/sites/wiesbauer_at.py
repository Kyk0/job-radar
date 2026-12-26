"""Parser for karriere.wiesbauer.at (Next.js site with Prismic slices)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def job_id(url: str) -> str:
    slug = urlsplit(url).path.strip("/").split("/")[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def parse_list(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    # The apprenticeship teaser links some jobs too; only the job_cards list is complete
    boxes = tree.css("section[data-slice-type='job_cards']")
    if not boxes:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for box in boxes:
        for a in box.css("a[href]"):
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            title = text(a.css_first("h4"))
            if urlsplit(url).netloc != urlsplit(ctx.url).netloc or not title:
                continue
            jobs[url] = ParsedJob(
                external_id=job_id(url), url=url, title=title,
                location_raw=text(a.css_first("p.w-fit")) or None,
                department=text(a.css_first("p.inline")) or None,
                employment_type=text(a.css_first("div.gap-1")) or None,
            )
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("h1"))
    parts = tree.css(
        "section[data-slice-type='richtext'], section[data-slice-type='heading']"
    )
    if not title or not parts:
        raise ParseError("not a job page")
    description = "".join(p.html for p in parts if text(p))
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
    )

    # Line under the title: "Vollzeit (38,5 Std.) | Wien" or "Ausbildungsdauer: 3 Jahre | Wien"
    sub = text(tree.css_first("h1 + div p"))
    if "|" in sub:
        kind, place = (s.strip() for s in sub.rsplit("|", 1))
        job.location_raw = place or None
        if re.search(r"zeit|geringfügig|praktikum", kind, re.I):
            job.employment_type = kind

    plain = " ".join(" ".join(p.text(separator=" ") for p in parts).split())
    if "brutto" in plain.lower():
        amounts = [
            float(n.replace(".", "").replace(",", "."))
            for n in re.findall(r"(?:EUR|€)\s*(\d{1,3}(?:\.\d{3})+(?:,\d\d)?|\d+(?:,\d\d)?)", plain)
        ]
        amounts = [n for n in amounts if n >= 500]  # ignore small bonuses
        if amounts:
            job.salary_min, job.salary_max = min(amounts), max(amounts)
            job.salary_currency = "EUR"
            # monthly figures are four digits at most; larger ones are yearly
            job.salary_period = "month" if job.salary_max < 10000 else "year"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
