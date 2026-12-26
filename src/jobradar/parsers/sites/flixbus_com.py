import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def job_id(url: str) -> str:
    value = parse_qs(urlsplit(url).query).get("jobid", [""])[0]
    if not value.isdigit():
        raise ParseError(f"no job id in {url}")
    return value


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first(".job-detail__left__top h1"))
    content = tree.css_first(".job-detail__right__container__content")
    if not title or content is None:
        raise ParseError("no job on the page")
    # "City:" and "Department:" are <strong> labels followed by a bare text node.
    # The recruiter paragraph is deliberately never read.
    fields = {}
    for label in tree.css(".job-detail__left__top p:not(.job-recruiter) > strong"):
        node = label.next
        if node is not None and node.tag == "-text":
            fields[text(label).rstrip(":").lower()] = " ".join(node.text().split()) or None
    for junk in content.css("script, style, form, iframe, div[id^='youtube-container']"):
        junk.decompose()
    description = EMAIL.sub("", content.inner_html or "").strip() if text(content) else None
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        location_raw=fields.get("city"), department=fields.get("department"),
        description_html=description,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first(".header__slider")
    if box is None:
        raise ParseError("no job slider")
    jobs = {}
    for a in box.css(".headerJob a[href*='jobid=']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first("h6"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[url] = ParsedJob(job_id(url), url, title)
    # The home page only features a few jobs, so this is never the full list.
    return ParseResult(list(jobs.values()), complete=False,
                       next_urls=[(url, "detail") for url in jobs])
