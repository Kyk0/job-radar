"""Parser for the Kirchhoff Automotive (DE) career site."""
import html
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# The JSON-LD on job pages names countries in German.
COUNTRIES = {"polen": "Poland", "deutschland": "Germany", "portugal": "Portugal", "usa": "USA",
             "rumänien": "Romania", "ungarn": "Hungary", "spanien": "Spain", "china": "China",
             "mexiko": "Mexico", "kanada": "Canada"}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(\+\d|\(0\d)[\d\s()/.–-]{6,}\d")


def job_id(url: str) -> str:
    m = re.search(r"/job_advertisement/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def clean(value: object) -> str:
    return " ".join(html.unescape(str(value or "")).split())


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def description(root: LexborNode, title: str) -> str | None:
    parts = []
    for section in root.iter():
        widgets = [
            w for w in section.css(".elementor-widget-heading, .elementor-widget-text-editor")
            # widgets hidden on every screen size hold internal fields
            if "elementor-hidden-desktop" not in (w.attributes.get("class") or "")
        ]
        # call-to-action and contact sections consist of headings only
        if not any("elementor-widget-text-editor" in (w.attributes.get("class") or "") for w in widgets):
            continue
        for w in widgets:
            if "elementor-widget-text-editor" in (w.attributes.get("class") or ""):
                if text(w):
                    parts.append(w.inner_html.strip())
            elif text(w) and text(w) != title:
                parts.append(f"<h2>{html.escape(text(w))}</h2>")
    out = "\n".join(parts)
    return PHONE.sub("", EMAIL.sub("", out)) or None


def parse_detail(tree: LexborHTMLParser, url: str) -> ParseResult:
    root = tree.css_first('div[data-elementor-type="single-post"]')
    if root is None:
        raise ParseError("no job content")
    data = posting(tree)
    title = clean(data.get("title")) or text(root.css_first("h1, h2.elementor-heading-title"))
    if not title:
        raise ParseError("no job title")
    place = data.get("jobLocation") or {}
    if isinstance(place, list):
        place = place[0] if place else {}
    address = place.get("address") or {}
    country = clean(address.get("addressCountry"))
    country = COUNTRIES.get(country.lower(), country)
    location = ", ".join(x for x in (clean(address.get("addressLocality")), country) if x)
    kind = data.get("employmentType")
    if isinstance(kind, list):
        kind = ", ".join(map(str, kind))
    job = ParsedJob(
        external_id=job_id(url), url=url, title=title,
        description_html=description(root, title),
        location_raw=location or None,
        department=clean(data.get("occupationalCategory")) or None,
        employment_type=clean(kind) or None,
        requisition_id=clean(data.get("jobPostingNumber")) or None,
        published_at=parse_date(data.get("datePosted")),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx.url)
    box = tree.css_first("div.lumesse-job-list")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("a.lumesse-job-item[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first(".lumesse-job-title"))
        if not title:
            raise ParseError(f"no title for {url}")
        place = [text(a.css_first(".lumesse-job-location")), text(a.css_first(".lumesse-job-country"))]
        jobs[url] = ParsedJob(
            job_id(url), url, title,
            location_raw=", ".join(x for x in place if x) or None,
            department=clean(a.attributes.get("data-bereich")) or None,
        )
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
