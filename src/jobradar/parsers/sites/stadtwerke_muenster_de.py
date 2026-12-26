"""Parser for the career site of Stadtwerke Münster."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/stellenausschreibung/([^/?#]+)")
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w|\bTel(\.|efon)|Ansprechpartner")


def job_id(url: str) -> str:
    m = JOB_PATH.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(tree: LexborHTMLParser) -> str | None:
    parts = []
    for section in tree.css("main div.c-section"):
        # header, breadcrumb, contact cards, company boilerplate and the application form
        if section.css_first(".c-hero, .c-breadcrumb, .c-cards, .c-message, dialog"):
            continue
        # the contact heading sits in its own block if the cards are missing
        if "rund um Jobs" in text(section):
            continue
        for block in section.css("div.c-text"):
            for node in block.css("p, li"):
                if CONTACT.search(text(node)) or node.css_first("a[href^='mailto:'], a[href^='tel:']"):
                    node.decompose()
            if text(block):
                parts.append(block.html)
    return "\n".join(parts) or None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("h1"))
    if not title:
        raise ParseError("no job title")
    job = ParsedJob(external_id=job_id(ctx.url), url=ctx.url, title=title,
                    description_html=description(tree))
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("div.c-cards--filter")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    cards = box.css("div.c-card")
    for card in cards:
        link = card.css_first("a[href*='/stellenausschreibung/']")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        slug = job_id(url)
        # speculative application, not an open job
        if slug.startswith("initiativbewerbung"):
            continue
        title = text(card.css_first("h3"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[slug] = ParsedJob(external_id=slug, url=url, title=title)
    if cards and not jobs and not box.css_first("a[href*='/stellenausschreibung/']"):
        raise ParseError("cards without job links")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
