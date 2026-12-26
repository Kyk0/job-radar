"""Vilnius University career pages (https://www.vu.lt/karjera)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

CONTACT = re.compile(r"[\w.+-]+\s?(?:@|\(at\)|\[at\])\s?[\w-]+\.\w+|\+\s?370|\btel\.|\b8[\s-]?[56]\d{2}[\s-]?\d", re.I)
CONTACT_HEAD = re.compile(r"kontaktin|kontaktai|pasiteirauti|contact", re.I)
NUM = r"(\d{1,3}(?:[ .]\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)"
EUR = r"\s*(?:Eur|€)"


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/karjera/([^/?#]+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def amount(s: str) -> float:
    return float(re.sub(r"[ .](?=\d{3})", "", s).replace(",", "."))


def salary(job: ParsedJob, body: str) -> None:
    for m in re.finditer(r"atlygi(?:nim\w*)?", body, re.I):
        part = body[m.end():m.end() + 80]
        both = re.search(rf"{NUM}(?:{EUR}\w*)?\s*(?:iki|-|–)\s*{NUM}{EUR}", part)
        one = re.search(rf"(?:\b(nuo|iki)\s+)?{NUM}{EUR}", part)
        if both:
            job.salary_min, job.salary_max = amount(both[1]), amount(both[2])
        elif one:
            value = amount(one[2])
            job.salary_min = None if one[1] == "iki" else value
            job.salary_max = None if one[1] == "nuo" else value
        else:
            continue
        job.salary_currency, job.salary_period = "EUR", "month"
        return


def clean_description(content: LexborNode) -> str:
    """Drop contact blocks: the heading, what follows it up to a blank line, and any email or phone."""
    drop, in_contacts, seen = [], False, False
    for node in content.iter():
        line = text(node)
        if CONTACT_HEAD.search(line) and len(line) < 100:
            drop.append(node)
            in_contacts, seen = True, False
        elif in_contacts and line:
            if "Konfidencialum" in line:
                in_contacts = False
            else:
                drop.append(node)
                seen = True
        elif in_contacts and seen:
            in_contacts = False
    for node in drop:
        node.decompose()
    for node in content.css("p, li, tr, h2, h3, h4, div.table"):
        if CONTACT.search(text(node)) or node.css_first("a[href^='mailto:'], a[href^='tel:']"):
            node.decompose()
    out = content.html or ""
    # anything left outside those blocks
    return re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\+\s?370[\d\s()-]{6,}", "", out)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("main [class*='_RichTextContent_']")
    title = text(tree.css_first("main h1"))
    if content is None or not title:
        raise ParseError("no job title or text")
    published = tree.css_first("meta[property='article:published_time']")
    updated = tree.css_first("meta[property='article:modified_time']")
    body = text(content)
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        department=text(tree.css_first("main a[href*='departments=']")) or None,
        published_at=parse_date(published.attributes.get("content")) if published else None,
        updated_at=parse_date(updated.attributes.get("content")) if updated else None,
    )
    part = re.search(r"(\d+(?:[.,]\d+)?)\s*etat", title) or re.search(r"Etato dalis\s*:\s*(\d+(?:[.,]\d+)?)", body)
    if part:
        job.employment_type = f"{part[1]} etato"
    if re.search(r"hibridin\w+ darbo", body, re.I):
        job.workplace = "hybrid"
    salary(job, body)
    job.description_html = clean_description(content)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    main = tree.css_first("main")
    if main is None:
        raise ParseError("no main content")
    jobs = {}
    for a in main.css("[class*='_LinkGroupItem_'] a[href*='/karjera/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs[url] = ParsedJob(job_id(url), url, text(a))
    raw = body.decode("utf-8", "replace")
    # the page data carries the page count and an empty array when nothing is open
    paging = re.search(r'\\?"pagination\\?":\{\\?"pages\\?":(\d+)', raw)
    if not jobs:
        empty = "Darbo skelbimų nerasta" in text(main) or re.search(r'\[\],\\?"locale\\?":\\?"\w+\\?",\\?"careerLink', raw)
        if not empty:
            raise ParseError("no job list")
    pages = int(paging[1]) if paging else 1
    base = urlsplit(ctx.url)._replace(query="", fragment="").geturl()
    next_urls = [(url, "detail") for url in jobs]
    if ctx.page_type == "listing":
        next_urls += [(f"{base}?page={n}", "page") for n in range(2, pages + 1)]
    return ParseResult(list(jobs.values()), complete=pages <= 1, next_urls=next_urls)
