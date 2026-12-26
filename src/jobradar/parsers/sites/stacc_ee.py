"""Parser for the STACC OÜ career pages (stacc.ee)."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# Company boilerplate that follows the job text on every job page.
GENERIC = re.compile(r"mile-long list|feel at home|modern office|stories from our team", re.I)
CONTACT = re.compile(r"more information|contact|[\w.+-]+@[\w-]+\.\w+|\+372", re.I)


def job_id(url: str) -> str:
    m = re.search(r"/(?:career|karjaar)/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def published(tree: LexborHTMLParser):
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            graph = json.loads(script.text()).get("@graph", [])
        except (ValueError, AttributeError):
            continue
        for item in graph:
            if item.get("@type") == "WebPage" and item.get("datePublished"):
                return parse_date(item["datePublished"])
    return None


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    post = tree.css_first('div[data-elementor-post-type="careers"]')
    if post is None:
        raise ParseError("no job post")
    title = text(post.css_first("h1"))
    if not title:
        raise ParseError("no job title")

    location = None
    m = re.search(r"Location\s*:\s*(.*?)\s*(?:More information|Application deadline|Contact|$)",
                  next((text(p) for p in post.css("p") if "Location" in text(p)), ""))
    if m:
        location = m.group(1) or None

    parts = []
    for section in post.css("section.elementor-top-section"):
        if section.css_first("h1"):  # hero: title and a company-wide slogan
            continue
        if any(GENERIC.search(text(h)) for h in section.css("h2")):
            break
        for widget in section.css(".elementor-widget-heading, .elementor-widget-text-editor"):
            box = widget.css_first(".elementor-widget-container")
            if box is None:
                continue
            for node in box.css("p, li"):
                if CONTACT.search(text(node)) and (
                        node.css_first('a[href^="mailto:"]') or "@" in text(node)
                        or re.match(r"(Location|More information|Contact)", text(node))):
                    node.decompose()
            if text(box):
                parts.append(box.inner_html.strip())

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="\n".join(parts), location_raw=location,
        published_at=published(tree),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    box = tree.css_first(".elementor-widget-shortcode .elementor-shortcode")
    if box is None:
        raise ParseError("no job list")
    rows = box.css(".careers-row")
    if not rows and box.css_first("a[href]"):
        raise ParseError("job list markup changed")
    jobs = []
    for row in rows:
        a = row.css_first(".career-button a[href]") or row.css_first("a[href]")
        title = text(row.css_first(".career-title"))
        if a is None or not title:
            raise ParseError("job row without link or title")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs.append(ParsedJob(job_id(url), url, title))
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
