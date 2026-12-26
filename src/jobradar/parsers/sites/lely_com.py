"""Parser for the Lely (NL) career site."""
import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|(?:\+31|\b0)(?:[\s()-]*\d){9}\b|wa\.me/")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/vacatures/([^/?#]+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def info(root: LexborNode, icon: str) -> str | None:
    for li in root.css("li"):
        if li.css_first(f"span.icon-{icon}"):
            return text(li.css_first("span.content")) or None
    return None


def salary(value: str | None) -> dict:
    nums = [float(n) for n in re.findall(r"\d+", re.sub(r"(?<=\d)[.,](?=\d{3})", "", value or ""))]
    # The bare figures are gross euros per month; anything outside that range is left out.
    if not nums or not all(1000 <= n <= 20000 for n in nums):
        return {}
    return {"salary_min": min(nums), "salary_max": max(nums),
            "salary_currency": "EUR", "salary_period": "month"}


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css("script[type='application/ld+json']"):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    data = posting(tree)
    title = text(tree.css_first(".hero.is-job h1")) or " ".join((data.get("title") or "").split())
    if not title:
        raise ParseError("no job title")
    parts = []
    for block in tree.css("main div.general-content"):
        if text(block.css_first("h2")).lower().startswith(("over lely", "about lely")):
            continue
        for node in block.css("div.actions, form, script, style"):
            node.decompose()
        for node in block.css("p, li"):
            if CONTACT.search(node.html or ""):
                node.decompose()
        parts.append(block.html or "")
    card = tree.css_first(".card.is-job-info")
    place = data.get("jobLocation")
    address = (place.get("address") if isinstance(place, dict) else None) or {}
    pay = data.get("baseSalary")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="".join(parts) or None,
        location_raw=(info(card, "country") if card else None) or address.get("addressLocality") or None,
        country=address.get("addressCountry") or None,
        employment_type=(info(card, "time") if card else None) or data.get("employmentType") or None,
        published_at=parse_date(data.get("datePosted")),
        **salary((info(card, "money") if card else None) or (pay if isinstance(pay, str) else None)),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    box = tree.css_first(".vacancy-overview-results")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = {}
    for card in box.css("div.card.is-job"):
        a = card.css_first("a.card-job-link[href]")
        if a is None:
            raise ParseError("job card without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs[url] = ParsedJob(
            job_id(url), url, text(card.css_first(".card-title")),
            location_raw=info(card, "country"), employment_type=info(card, "time"),
            **salary(info(card, "money")))
    found = re.search(r"\d+", text(box.css_first(".vacancy-overview-count")))
    total = int(found.group()) if found else None
    if not jobs and total != 0:
        raise ParseError("no job cards, but the page does not say there are no jobs")

    # Pager hrefs are malformed ("/nl-NL%2Fvacatures/?page=2"), so only the page number is used.
    pages = [1]
    for a in box.css("a.pagination-link[href]"):
        number = parse_qs(urlsplit(a.attributes.get("href") or "").query).get("page", [""])[0]
        if number.isdigit():
            pages.append(int(number))
    base = ctx.url.split("?")[0]
    next_urls = [(f"{base}?page={n}", "page") for n in range(2, max(pages) + 1)
                 if f"{base}?page={n}" != ctx.url]
    next_urls += [(url, "detail") for url in jobs]
    return ParseResult(list(jobs.values()), complete=max(pages) == 1,
                       next_urls=next_urls, expected_count=total)
