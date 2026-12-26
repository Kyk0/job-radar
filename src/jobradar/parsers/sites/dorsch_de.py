"""Parser for the Dorsch-Gruppe (DE) career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def job_id(url):
    m = re.search(r"/job-angebot/([^/]+)/?$", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node):
    return " ".join(node.text(separator=" ").split()) if node else ""


def cell(row, selector):
    values = (text(s).strip(" ,") for s in row.css(f"{selector} span"))
    return ", ".join(v for v in values if v) or None


def json_location(tree):
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
            if data.get("@type") != "JobPosting":
                continue
            address = data["jobLocation"]["address"]
            parts = [address.get("addressLocality"), address.get("addressCountry")]
        except (ValueError, AttributeError, KeyError, TypeError):
            continue
        # "Mehrere Städte" means "several cities", not a place
        return ", ".join(p for p in parts if p and p != "Mehrere Städte") or None
    return None


def parse_detail(tree, ctx):
    box = tree.css_first("div.mediatis-Jobs-detail")
    if box is None:
        raise ParseError("no job text")
    title = text(box.css_first(".csc-firstHeader"))
    if not title:
        raise ParseError("no job title")
    location = json_location(tree)
    parts = []
    for child in box.iter():
        # the rule separates the advert from the general company text
        if child.tag == "hr":
            break
        classes = child.attributes.get("class") or ""
        if "csc-header" in classes or "news-backlink" in classes:
            continue
        for node in child.css("p, li"):
            if EMAIL.search(node.html) or "mailto:" in node.html or "tel:" in node.html:
                node.decompose()
        if not EMAIL.search(child.html):
            parts.append(child.html)
    description = "\n".join(parts).strip()
    # published_at is left out: the page's datePosted is the same on every job (render date)
    job = ParsedJob(job_id(ctx.url), ctx.url, title, location_raw=location,
                    description_html=description or None)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    table = tree.css_first("div.mediatis-Jobs-table")
    if table is None:
        raise ParseError("no job table")
    jobs = {}
    for row in table.css(".mediatis-Jobs-table-row"):
        link = row.css_first("a.mediatis-Jobs-table-link[href]")
        if link is None:
            raise ParseError("job row without link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        jobs[url] = ParsedJob(
            job_id(url), url, text(link),
            location_raw=cell(row, ".mediatis-Jobs-table-row-location"),
            employment_type=cell(row, ".mediatis-Jobs-table-row-types"),
        )
    # the whole list is on one page; filtering happens in the browser
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
