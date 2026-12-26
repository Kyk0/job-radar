"""KindlustusEst Kindlustusmaakler career pages."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
COMPANY = "KindlustusEst Kindlustusmaakler OÜ"
CLOSED = re.compile(r"konkurss\s+(on\s+)?lõppenud", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]*\w")
PHONE = re.compile(r"(?<![\w/])\+?\d{3,4}[ \u00a0-]?\d{2,4}[ \u00a0-]?\d{2,4}(?![\w/])")


def job_id(url: str) -> str:
    m = re.fullmatch(r"/karjaar/([^/]+)/?", urlsplit(url).path)
    if not m or m.group(1) == "vabad-tookohad":
        raise ParseError(f"not a job url: {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    hero = tree.css_first("section.job-hero")
    title = text(hero.css_first("h1")) if hero else ""
    body = hero.css_first(".job-hero__body") if hero else None
    if not title or body is None:
        raise ParseError("no job text")
    chips = {}
    for chip in hero.css(".job-hero__chip"):
        for key in ("mdi-map-marker", "mdi-account"):
            if chip.css_first(f"i.{key}"):
                chips[key] = text(chip) or None
    description = PHONE.sub("", EMAIL.sub("", body.html))
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=description,
                    location_raw=chips.get("mdi-map-marker"),
                    employment_type=chips.get("mdi-account"))
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("section.roles")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = []
    cards = box.css(".role")
    for card in cards:
        link = card.css_first(".role__actions a[href]")
        title = text(card.css_first(".role__title"))
        if link is None or not title:
            raise ParseError("unexpected job card")
        meta = [text(s) for s in card.css(".role__meta span:not(.role__dot)")]
        # Ended competitions stay on the page as cards; they are not open jobs.
        if CLOSED.search(title) or any(CLOSED.search(m) for m in meta):
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        jobs.append(ParsedJob(job_id(url), url, title,
                              location_raw=meta[0] if meta else None,
                              employment_type=meta[1] if len(meta) > 1 else None))
    # No cards is only trusted as "no jobs" when the page says so.
    if not cards and not re.search(r"\b0 ametikohta|ei ole (hetkel )?(avatud|vabu)|puuduvad", text(box), re.I):
        raise ParseError("no job cards and no empty-list message")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs], company_name=COMPANY)
