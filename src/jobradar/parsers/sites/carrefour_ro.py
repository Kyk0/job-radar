"""Carrefour Romania careers. The list page embeds every store with its job openings as JSON."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def clean(value) -> str:
    return " ".join(str(value or "").split())


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    m = re.search(r"/detalii/(\d+)", ctx.url)
    content = tree.css_first("div.job-description")
    if not m or content is None:
        raise ParseError("not a job page")
    data = {}
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            item = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("@type") == "JobPosting":
            data = item
    h1 = tree.css_first(".single-header h1")
    title = clean(h1.text() if h1 else data.get("title"))
    if not title:
        raise ParseError("no job title")
    # header line is "<store> - <schedule>"
    line = tree.css_first(".single-header p")
    store, _, schedule = clean(line.text() if line else "").rpartition(" - ")
    if not store:
        store, schedule = schedule, ""
    address = (data.get("jobLocation") or {}).get("address") or {}
    location = ", ".join(x for x in (store, clean(address.get("addressLocality"))) if x)
    return ParseResult([ParsedJob(
        external_id=m.group(1), url=ctx.url, title=title,
        description_html=content.html if clean(content.text()) else None,
        location_raw=location or None,
        employment_type=clean(data.get("employmentType")) or schedule or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    source = body.decode("utf-8", "replace")
    start = re.search(r"app\.allStores\s*=\s*(?=\[)", source)
    if not start:
        raise ParseError("no store list")
    try:
        stores = json.JSONDecoder().raw_decode(source, start.end())[0]
        jobs = {}
        for store in stores:
            city = clean((store.get("city") or {}).get("name"))
            location = ", ".join(x for x in (clean(store.get("name")), city) if x)
            for item in store["job_openings"]:
                if item.get("status") == 0:
                    continue
                job_id = str(int(item["id"]))
                url = urljoin(ctx.url, f"/corporate/cariere/detalii/{job_id}")
                jobs[job_id] = ParsedJob(
                    external_id=job_id, url=url, title=clean(item["title"]),
                    location_raw=location or None,
                    published_at=parse_date(item.get("publish_date")),
                )
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise ParseError(f"bad store list: {error}") from error
    claimed = re.search(r"(\d+)\s+posturi disponibile", source)
    return ParseResult(
        list(jobs.values()),
        next_urls=[(job.url, "detail") for job in jobs.values()],
        expected_count=int(claimed.group(1)) if claimed else None,
    )
