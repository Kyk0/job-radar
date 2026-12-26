"""Dr. Max (CZ) Group HQ career page, https://www.drmax.eu/en/career"""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"\+\d{1,3}(?:[ \u00a0-]?\d{3}){3}")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    # the slug ends in a short code that survives a retitled position
    m = re.search(r"/position/(?:[^/]*-)?([A-Za-z0-9]+)/?$", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    main = tree.css_first("main section.content")
    title = text(main.css_first("h2.title-1")) if main else ""
    boxes = main.css("p.text-1, div.position, div.job__box") if main else []
    if not title or not boxes:
        raise ParseError("no job title or text")
    description = "".join(node.html for node in boxes)
    description = PHONE.sub("", EMAIL.sub("", description))

    # "Employment form: <span>..</span>" - the label is a bare text node before the value
    employment = None
    info = main.css_first("div.position")
    if info:
        m = re.search(r"Employment form:\s*<span[^>]*>(.*?)</span>", info.html, re.S)
        if m:
            employment = text(LexborHTMLParser(m.group(1)).body) or None

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description, employment_type=employment,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    # the same box class also holds links to the country career sites
    if tree.css_first("main div.job__card-box") is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for a in tree.css("main div.job__card-box a[href*='/position/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first(".job__card-title"))
        if not title:
            raise ParseError(f"job card without title: {url}")
        jobs[job_id(url)] = ParsedJob(
            job_id(url), url, title,
            location_raw=text(a.css_first(".job__card-city")) or None,
        )
    if not jobs and tree.css_first("main a[href*='/position/']"):
        raise ParseError("job links outside the known list")
    return ParseResult(list(jobs.values()), next_urls=[(j.url, "detail") for j in jobs.values()])
