"""Parser for the career site of Ideal Versicherung (DE)."""
import re
from urllib.parse import unquote, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"/Stellenangebote/Jobs/([^/?#]+)/?(?:[?#]|$)")
CONTACT = re.compile(r"Ansprechpartner|Telefon|[\w.+-]+@[\w-]+\.\w+", re.I)


def job_id(url: str) -> str:
    m = JOB_PATH.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return unquote(m.group(1))


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(tree: LexborHTMLParser) -> str:
    parts = []
    # The card holds: intro and title, job text, apply buttons, contact person.
    for section in tree.css("div.job-description section > div > section"):
        if section.css_first("a[href*='/Bewerben'], a[href*='/api/hr/print']") or CONTACT.search(
            text(section.css_first("h2"))
        ):
            break
        for node in section.css("p, li, div:not(:has(div, ul, p))"):
            if CONTACT.search(text(node)):
                node.decompose()
        for node in section.css("img, i, script, style, form"):
            node.decompose()
        if text(section):
            parts.append(section.html or "")
    return "".join(parts)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        title = text(tree.css_first("div.job-description h1"))
        if not title:
            raise ParseError("no job title")
        return ParseResult([ParsedJob(
            external_id=job_id(ctx.url), url=ctx.url, title=title,
            description_html=description(tree) or None,
        )], complete=False)

    boxes = tree.css("div.pimcore_area_jobs")
    if not boxes:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for box in boxes:
        for a in box.css("a[href*='/Stellenangebote/Jobs/']"):
            url = urljoin(ctx.url, (a.attributes.get("href") or "").strip())
            if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
                continue
            title = text(a.css_first("h3"))
            if not title:
                raise ParseError(f"no title for {url}")
            key = job_id(url)
            jobs[key] = ParsedJob(key, url, title)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
