"""Parser for the career site of Krankenhaus Freudenstadt (TYPO3)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# contact details and contact-person blocks, never part of the description
CONTACT = re.compile(
    r"@|\(at\)|Bei Fragen|Rückfragen|Ansprechpartner|Auskünfte|zur Verfügung|erreichen (Sie|mich|uns)|"
    r"Telefon|Tel\.|\b0\d{3,5}\s*[/ -]\s*\d{2,}", re.I)


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def inline_text(node) -> str:
    # no separator: titles may be split by inline tags in the middle of a word
    return " ".join(node.text().split()) if node else ""


def host(url: str) -> str:
    return urlsplit(url).netloc.lower().removeprefix("www.")


def job_id(url: str) -> str:
    slug = urlsplit(url).path.strip("/")
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def parse_list(tree, ctx) -> ParseResult:
    # the job lists live in the sidebar flyouts, one per department
    box = tree.css_first("#sidenav")
    if box is None or box.css_first(".vertical-subnav") is None:
        raise ParseError("no job navigation")
    jobs = {}
    for group in box.css(".vertical-subnav"):
        department = text(group.css_first("h3.h4")).replace("- ", "-").replace("-&", "- &") or None
        for a in group.css(".frame a[href]"):
            url = urljoin(ctx.url, (a.attributes.get("href") or "").strip()).split("#")[0]
            path = urlsplit(url).path.strip("/")
            title = inline_text(a)
            # jobs are /<department>/<slug>; skips other domains, files and mail links
            if host(url) != host(ctx.url) or "/" not in path or not title:
                continue
            if path.startswith("fileadmin/") or url.lower().endswith(".pdf"):
                continue
            jobs.setdefault(url, ParsedJob(job_id(url), url, title, department=department))
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def parse_detail(tree, ctx) -> ParseResult:
    title = inline_text(tree.css_first(".headline-box h1"))
    # the sidebar uses the same container classes, so drop it first
    for node in tree.css("#sidebar, nav, footer"):
        node.decompose()
    main = tree.css_first("div.container-fluid.white")
    if not title or main is None:
        raise ParseError("no job title or text")
    parts = []
    for frame in main.css(".frame-type-text, .frame-type-header, .frame-type-textmedia, .frame-type-bullets"):
        if frame.css_first("a[href^='tel:'], a[href^='mailto:'], a[data-mailto-token]"):
            # a frame may mix job text and contact lines: drop only those blocks
            for node in frame.css("p, li"):
                if node.css_first("a[href^='tel:'], a[href^='mailto:'], a[data-mailto-token]"):
                    node.decompose()
            if not frame.css_first("ul"):
                continue
        # a short frame with contact wording is a contact box: its other lines hold the name
        if not frame.css_first("ul") and CONTACT.search(text(frame)):
            continue
        for node in frame.css("p, li"):
            if CONTACT.search(text(node)):
                node.decompose()
        if text(frame):
            parts.append(frame.html)
    description = "\n".join(parts)
    plain = text(LexborHTMLParser(description).body) if parts else ""
    place = re.search(r"Standort\s+(Freudenstadt|Horb)", plain)
    hours = next((text(h) for h in main.css("h2, h3, h4")
                  if re.search(r"Vollzeit|Teilzeit|Voll- |Minijob|geringfügig", text(h), re.I)), None)
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        location_raw=place.group(1) if place else None,
        department=text(tree.css_first(".headline-box h4")) or None,
        employment_type=hours,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
