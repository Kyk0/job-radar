"""Enreach careers (Craft CMS with a Sprig-paginated vacancy list)."""
import json
import re
from urllib.parse import unquote, urlencode, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# Adverts end with "questions? contact <name> via <phone/email>": drop such blocks.
CONTACT = re.compile(
    r"[\w.+-]+@[\w-]+\.\w+|(?:\+\d|\b0\d)[\d\s()./-]{7,}\d|"
    r"(?i:contact\s+(?:op\s+(?:te\s+nemen\s+)?met|opnemen\s+met|with)\b|neem\b[^.!?]{0,60}\bcontact\b|"
    r"reach out to|get in touch with)"
)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/careers/([^/?#]+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return unquote(m.group(1))


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        nodes = data.get("@graph", [data]) if isinstance(data, dict) else data
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") == "JobPosting":
                return node
    return {}


def description(tree: LexborHTMLParser) -> str:
    parts = []
    for section in tree.css(".va-column .page-builder--article section"):
        for node in section.css("p, li"):
            if CONTACT.search(text(node)):
                node.decompose()
        for node in section.css("script, style, form, img, picture"):
            node.decompose()
        # a heading left without any body text is dropped with its section
        if section.css_first("p, li"):
            parts.append(section.html)
    return "".join(parts)


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("main h1"))
    if not title or tree.css_first(".va-column") is None:
        raise ParseError("no job title or text")
    data = posting(tree)
    places = data.get("jobLocation") or []
    if isinstance(places, dict):
        places = [places]
    cities = [(p.get("address") or {}).get("addressLocality") for p in places]
    kind = data.get("employmentType")
    if isinstance(kind, list):
        kind = ", ".join(kind)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description(tree),
        location_raw=", ".join(c for c in cities if c) or None,
        department=data.get("occupationalCategory") or None,
        employment_type=kind or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def page_urls(tree: LexborHTMLParser, ctx: ParseContext) -> list[str]:
    """The pager is buttons only; rebuild the GET request that htmx would send."""
    pages = []
    for button in tree.css("[data-overview-pager] [data-hx-vals]"):
        m = re.search(r'"page"\s*:\s*"?(\d+)', button.attributes.get("data-hx-vals") or "")
        if m:
            pages.append(int(m.group(1)))
    if max(pages, default=1) < 2:
        return []
    for node in tree.css(".sprig-component[data-hx-get][data-hx-vals]"):
        config = json.loads(node.attributes.get("data-hx-vals") or "{}").get("sprig:config")
        if config and node.css_first("[data-overview-grid]"):
            base = node.attributes.get("data-hx-get") or ""
            sep = "&" if "?" in base else "?"
            return [urljoin(ctx.url, base) + sep + urlencode({"sprig:config": config, "page": n})
                    for n in range(2, max(pages) + 1)]
    raise ParseError("pager found but no way to request further pages")


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", "replace"))
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    grid = tree.css_first("[data-overview-grid]")
    if grid is None:
        raise ParseError("no vacancy list")
    jobs = []
    for card in grid.css("a.vo-card[href]"):
        url = urljoin(ctx.url, card.attributes.get("href") or "")
        if not urlsplit(url).path.count("/careers/"):
            continue
        jobs.append(ParsedJob(
            external_id=job_id(url), url=url, title=text(card.css_first(".vo-card__title")),
            location_raw=", ".join(text(t) for t in card.css(".vo-tag") if text(t)) or None,
            department=text(card.css_first(".vo-card__team")) or None,
        ))
    more = page_urls(tree, ctx) if ctx.page_type == "listing" else []
    next_urls = [(j.url, "detail") for j in jobs] + [(u, "page") for u in more]
    return ParseResult(jobs, complete=ctx.page_type == "listing" and not more, next_urls=next_urls)
