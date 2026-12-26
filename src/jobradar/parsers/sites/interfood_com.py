"""Parser for the Interfood career site (interfood.com/en/careers/)."""
import html
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str | None:
    m = re.fullmatch(r"/en/careers/([^/]+)/?", urlsplit(url).path)
    return m.group(1) if m else None


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def scrub(value: str) -> str:
    """Remove contact emails and phone numbers that may appear in the advert."""
    value = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", value)
    return re.sub(r"\+\d[\d\s().-]{7,}\d", "", value)


def description(tree: LexborHTMLParser) -> str:
    parts = []
    for section in tree.css("main section"):
        classes = (section.attributes.get("class") or "").split()
        # colleague quotes carry names; button blocks are the apply/contact area
        if "social-section" in classes or section.css_first(".name-holder, .button-holder, form"):
            continue
        if "slider-section" in classes:
            # the slider is rebuilt as a plain list
            heading = text(section.css_first("h2"))
            items = []
            for slide in section.css(".slide"):
                line = " ".join(filter(None, (text(slide.css_first(".slide-title")),
                                              text(slide.css_first(".slide-subtitle")))))
                if line:
                    items.append(f"<li>{html.escape(line, quote=False)}</li>")
            if items:
                parts.append(f"<h2>{html.escape(heading, quote=False)}</h2><ul>{''.join(items)}</ul>")
        elif section.css_first(".offers-holder"):
            offers = section.css_first(".offer-list")
            if offers:
                parts.append(f"<h2>{html.escape(text(section.css_first('h2')), quote=False)}</h2>{offers.html}")
        elif "main-section" in classes:
            body = section.css_first("div[class*='col-md-']")
            if body and text(body):
                parts.append(body.inner_html.strip())
    return scrub("\n".join(parts))


def published(tree: LexborHTMLParser):
    for script in tree.css("script[type='application/ld+json']"):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        for item in data.get("@graph", []) if isinstance(data, dict) else []:
            if item.get("@type") == "WebPage":
                return parse_date(item.get("datePublished"))
    return None


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        slug = job_id(ctx.url)
        title = text(tree.css_first("main h1"))
        if not slug or not title:
            raise ParseError("not a job page")
        content = description(tree)
        if not content and not tree.css_first("main .share-container"):
            raise ParseError("no job text")
        return ParseResult([ParsedJob(
            external_id=slug, url=ctx.url, title=title,
            description_html=content or None, published_at=published(tree),
        )], complete=False)

    box = tree.css_first("#careers")
    if box is None:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    cards = box.css(".career-card")
    for card in cards:
        link = card.css_first("a[href*='/careers/']")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        slug = job_id(url)
        title = text(card.css_first(".career-title"))
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc or not slug or not title:
            continue
        job = ParsedJob(slug, url, title)
        for item in card.css("ul.list li"):
            value = text(item)
            if item.css_first("strong"):
                job.location_raw = value or None
            elif re.search(r"\bhours?\b", value, re.I):
                job.employment_type = value
            else:
                job.department = value.rstrip(". ") or None
        jobs[slug] = job
    if cards and not jobs:
        raise ParseError("job cards not understood")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
