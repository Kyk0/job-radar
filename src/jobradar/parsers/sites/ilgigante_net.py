"""Il Gigante (IT) career site."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w/])(?:\+39[\s.]?)?(?:0\d{1,3}|3\d{2})[\s./-]?\d{5,8}(?!\w)")


def job_id(url: str) -> str:
    value = parse_qs(urlsplit(url).query).get("id", [""])[0]
    if not value.isdigit():
        raise ParseError(f"no job id in {url}")
    return value


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def clean_title(raw: str) -> str:
    # Drop the hours/contract tail. The town stays: it is typed freely into the heading,
    # with no reliable separator from the role ("PANETTIERE Town (XX)", "BARISTA - bar - TOWN").
    tail = r"(?<![\w.])(?:nuova apertura|part[\s-]*ti+me|full[\s-]*time|pt\s*\d+|t\.\s*(?:ind|det)|tempo (?:det|ind))"
    return re.split(tail, raw, maxsplit=1, flags=re.I)[0].rstrip(" -–") or raw


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    main = tree.css_first("div[data-elementor-type='wp-page']")
    if main is None:
        raise ParseError("no page content")
    title = clean_title(text(main.css_first("h1")))
    if not title:
        raise ParseError("no job title")

    fields: dict[str, str] = {}
    for h4 in main.css("h4"):
        label, sep, value = text(h4).partition(":")
        if sep:
            fields[label.strip().upper()] = value.strip()

    parts = []
    for box in main.css("div[data-widget_type='heading.default'] div.elementor-widget-container"):
        if box.css_first("h1, h2, h4, a[href*='candidatura']") or not text(box):
            continue
        parts.append(box.inner_html.strip())
    description = PHONE.sub("", EMAIL.sub("", "\n".join(parts)))

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        location_raw=fields.get("LUOGO DI LAVORO") or None,
        department=fields.get("AREA") or None,
        employment_type=fields.get("ORARIO") or None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    boxes = tree.css("div.lista-offerte-container")
    if not boxes:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for box in boxes:
        for card in box.css("div.lista-offerte"):
            link = card.css_first("a[href*='singola-offerta-di-lavoro']")
            title = clean_title(text(card.css_first(".jet-services__title")))
            if link is None or not title:
                continue
            url = urljoin(ctx.url, link.attributes.get("href") or "")
            key = job_id(url)
            jobs[key] = ParsedJob(external_id=key, url=url, title=title)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
