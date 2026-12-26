import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/pozicija/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def salary(value: str) -> dict:
    # e.g. "1300-1600 €/mėn. į rankas"; spaces may separate thousands
    num = r"(\d{1,3}(?:[ \xa0]\d{3})+|\d+(?:[.,]\d+)?)"
    m = re.search(rf"{num}\s*(?:€|eur)?\s*(?:(?:[-–—]|iki)\s*{num})?\s*(?:€|eur)", value, re.I)
    if not m:
        return {}
    low, high = (float(re.sub(r"\s", "", g).replace(",", ".")) if g else None for g in m.groups())
    before = value[:m.start()].lower()
    if high is None:
        if "iki" in before:
            low, high = None, low
        elif "nuo" not in before:
            high = low
    lower = value.lower()
    period = "month" if "mėn" in lower else "hour" if "val" in lower else None
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR", "salary_period": period}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    main = tree.css_first("div.kp-main")
    if main is None:
        raise ParseError("no job text")
    labels = tree.css("aside.kp-aside dt")
    values = tree.css("aside.kp-aside dd")
    facts = {text(k).lower(): text(v) for k, v in zip(labels, values)}
    city = facts.get("miestas") or None
    title = text(tree.css_first("aside.kp-aside b.t"))
    if not title:
        title = text(tree.css_first(".kp-hero h1"))
        if city:
            title = title.removesuffix(f", {city}")
    if not title:
        raise ParseError("no title")

    parts = []
    # intro and tab panels only; tab buttons and "next" footers are navigation
    for node in main.css("div.kp-intro, div.kp-pan"):
        for junk in node.css(".kp-pan-f, button"):
            junk.decompose()
        parts.append(node.html)

    pay = text(tree.css_first(".kp-chips span.red")) or facts.get("atlyginimas", "")
    published = None
    for script in tree.css('script[type="application/ld+json"]'):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            published = parse_date(m.group(1))
            break

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        location_raw=city, department=facts.get("sritis") or None,
        description_html="".join(parts) or None, published_at=published, **salary(pay),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.kh-jobs")
    if box is None:
        raise ParseError("no job list")
    links = box.css("a[href*='/pozicija/']")
    if not links and box.css_first("a[href]"):
        raise ParseError("unrecognised links in job list")
    jobs = []
    for a in links:
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first("b"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs.append(ParsedJob(
            job_id(url), url, title,
            location_raw=a.attributes.get("data-city") or text(a.css_first("i")) or None,
            department=text(a.css_first("small")) or None,
        ))
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
