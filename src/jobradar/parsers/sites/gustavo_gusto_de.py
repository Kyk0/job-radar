"""Parser for the Gustavo Gusto career pages (WordPress, Themify builder)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

CONTENT = "main#content div[id^='themify_builder_content']"
GENDER = re.compile(r"\(\s*(?:[mwfdx]\s*[/|]\s*)+[mwfdx]\s*\)|\bmwd\b", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    slug = urlsplit(url).path.strip("/").split("/")[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def hidden(node: LexborNode) -> bool:
    """True if the builder hides the block on every screen size (stale content)."""
    while node is not None:
        classes = (node.attributes.get("class") or "").split()
        if {"hide-desktop", "hide-mobile", "hide-tablet", "hide-tablet_landscape"} <= set(classes):
            return True
        node = node.parent
    return False


def parse_list(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first(CONTENT)
    if box is None:
        raise ParseError("no page content")
    host = urlsplit(ctx.url).netloc.removeprefix("www.")
    jobs: dict[str, ParsedJob] = {}
    department = None
    last = None  # the job still waiting for its info line
    for module in box.css("div.module-text"):
        if hidden(module):
            continue
        value = text(module)
        link = module.css_first("a[href]")
        if link is not None:
            url = urljoin(ctx.url, link.attributes.get("href") or "")
            parts = urlsplit(url)
            title = text(link)
            if parts.netloc.removeprefix("www.") == host and GENDER.search(title):
                last = ParsedJob(job_id(url), url, title, department=department)
                jobs.setdefault(url, last)
            continue
        if last is not None and "Standort:" in value:
            kind, location = value.split("Standort:", 1)
            last.location_raw = location.strip() or None
            last.employment_type = kind.strip(" ,|") or None
            last = None
        elif 0 < len(value) <= 40 and ":" not in value:
            department = value
    if not jobs and not re.search(r"(keine|derzeit nicht)[^.!]{0,40}(Stellen|Jobs|Positionen)", text(box), re.I):
        raise ParseError("no job list")
    pages = []
    for a in box.css("a[href*='/offene-stellen-']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc == urlsplit(ctx.url).netloc and url != ctx.url and url not in pages:
            pages.append(url)
    next_urls = [(u, "page") for u in pages] + [(u, "detail") for u in jobs]
    return ParseResult(list(jobs.values()), next_urls=next_urls)


def published(tree: LexborHTMLParser):
    for script in tree.css("script[type='application/ld+json']"):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            return parse_date(m.group(1))
    return None


def headline(tree: LexborHTMLParser) -> str:
    for script in tree.css("script[type='application/ld+json']"):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("headline"):
                return " ".join(str(item["headline"]).split())
    return text(tree.css_first("title")).split(" - ")[0]


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first(CONTENT)
    if box is None:
        raise ParseError("no page content")
    sections: dict[str, list[str]] = {}
    current = None
    fields: dict[str, str] = {}
    label = None
    # The section headings are images, recognisable by their title attribute
    for module in box.css("div.module-image, div.module-text"):
        img = module.css_first("img[title]")
        if "module-image" in (module.attributes.get("class") or "").split():
            name = (img.attributes.get("title") or "").lower() if img else ""
            if "aufgaben" in name:
                current = "Deine Aufgaben"
            elif "profil" in name:
                current = "Dein Profil"
            elif "benefits" in name:
                current = None
            continue
        value = text(module)
        if label:
            fields.setdefault(label, value)
            label = None
        elif value.rstrip(":") in ("Standort", "Anstellungsart"):
            label = value.rstrip(":")
        elif current and value and not hidden(module):
            body = module.css_first("div.tb_text_wrap")
            if body is not None and body.html not in sections.setdefault(current, []):
                sections[current].append(body.html)
    description = "".join(f"<h3>{head}</h3>" + "".join(parts) for head, parts in sections.items())
    title = headline(tree)
    if not title or not (sections or fields):
        raise ParseError("not a job page")
    kind = fields.get("Anstellungsart")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None, location_raw=fields.get("Standort") or None,
        employment_type=kind.title() if kind and kind.isupper() else kind or None,
        published_at=published(tree),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
