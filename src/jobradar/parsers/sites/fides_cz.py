"""Parser for the Trade Fides career site (kariera.fides.cz)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"(?:\+420[\s\xa0]*)?\b\d{3}[\s\xa0]?\d{3}[\s\xa0]?\d{3}\b")


def job_id(url: str) -> str:
    m = re.search(r"/volne_pozice/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(tree: LexborHTMLParser) -> str:
    parts = []
    for section in tree.css("#main div.section"):
        # skip the hero banner, the contact form and the company-wide benefit tiles
        if section.css_first("h1, form") or "benefit" in text(section.css_first("h2")).lower():
            continue
        # quotes are signed by employees
        for node in section.css(".block-quote, .block-spacer, img, script, style, iframe"):
            node.decompose()
        for node in section.css("p, li"):
            content = text(node)
            if EMAIL.search(content) or PHONE.search(content):
                node.decompose()
        for node in section.css(".block-inline, .block-text"):
            if text(node):
                parts.append(node.inner_html.strip())
    return "\n".join(parts)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    meta = tree.css_first('meta[property="og:title"]')
    title = " ".join((meta.attributes.get("content") or "").split()) if meta else ""
    title = title or text(tree.css_first("title"))
    if not title or tree.css_first("#main") is None:
        raise ParseError("no job title or content")
    # tag pages share the job URL pattern; they only list other entries
    html = "" if tree.css_first("#main .entries") else description(tree)
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=html or None)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    if tree.css_first("#main .block-entries") is None:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    # the same job is repeated in the tab of every branch that offers it
    for entry in tree.css("#main .block-entries .entry"):
        link = entry.css_first(".entry-title a[href*='/volne_pozice/']")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        key = job_id(url)
        job = jobs.setdefault(key, ParsedJob(key, url, text(link)))
        location = text(entry.css_first(".entry-meta-articles_tags .entry-meta-value")) or text(
            entry.css_first(".entry-meta-get_tags_text .entry-meta-value"))
        job.location_raw = job.location_raw or location or None
        published = text(entry.css_first(".entry-meta-published .entry-meta-value"))
        if published:
            # Czech day-first date such as "30. 8. 2024"
            m = re.fullmatch(r"(\d{1,2})\. ?(\d{1,2})\. ?(\d{4})", published)
            if m:
                job.published_at = parse_date(f"{m[3]}-{int(m[2]):02}-{int(m[1]):02}")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
