"""Parser for the career site of Kelių priežiūra, AB."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_RE = re.compile(r"/darbo-skelbimai/(?:[^?#]*/)?jobad-(\d+)/?$")
PAGE_RE = re.compile(r"^/darbo-skelbimai(?:/p\d+)?/?$")
CONTACT_RE = re.compile(r"[\w.+-]+@[\w-]+\.\w+|(?:\+\s?370|\b8[\s-]?6)(?:[\s()-]*\d){7,8}")
NUM = r"(\d{1,2}[ \xa0]\d{3}|\d{3,5})(?:[.,]\d{1,2})?"
SALARY_RE = re.compile(rf"(?:{NUM}\s*(?:iki|-|–)\s*)?{NUM}\s*(?:Eur|EUR|€)")


def job_id(url: str) -> str:
    m = JOB_RE.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def salary(body: LexborNode) -> dict:
    for node in body.css("li, p"):
        line = text(node)
        if not re.search(r"užmokes|atlygi|atlyginim", line, re.I):
            continue
        m = SALARY_RE.search(line)
        if m:
            low, high = (float(re.sub(r"\s", "", v)) if v else None for v in m.groups())
            if low is None:
                low = high
                # "nuo X Eur" states only the lower bound
                if re.search(r"\bnuo\s*$", line[:m.start()]):
                    high = None
            return {"salary_min": low, "salary_max": high,
                    "salary_currency": "EUR", "salary_period": "month"}
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.jobads-preview")
    body = box.css_first("div.jobads-preview__body") if box else None
    title = text(tree.css_first("h1.main_title"))
    if body is None or not title:
        raise ParseError("no job text")
    for node in body.css("a.send-cv, form, script, style"):
        node.decompose()
    # drop lines that carry a contact person's phone or email
    for node in body.css("li, p"):
        if CONTACT_RE.search(text(node)) or node.css_first("a[href^='mailto:'], a[href^='tel:']"):
            node.decompose()
    description = CONTACT_RE.sub("", body.html or "")
    department = text(box.css_first(".position .title")) or None
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description,
        location_raw=text(box.css_first(".city .title")) or None,
        department=department,
        employment_type="Terminuota" if department and "Terminuot" in department else None,
        **salary(body),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.jobads-list")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("a.jobads-list__item[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first(".title"))
        if not title:
            raise ParseError("job without a title")
        jobs[job_id(url)] = ParsedJob(job_id(url), url, title)

    current = urlsplit(ctx.url).path.rstrip("/")
    pages = {}
    for a in tree.css("div.pager a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        path = urlsplit(url).path
        if PAGE_RE.match(path) and path.rstrip("/") != current:
            pages[url] = "page"
    next_urls = list(pages.items()) + [(j.url, "detail") for j in jobs.values()]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)
