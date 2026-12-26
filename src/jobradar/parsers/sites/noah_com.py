"""Parser for Noah careers (noah.com/careers)."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"/careers/([^/?#]+)/?(?:[?#]|$)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
WORKPLACES = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite"}


def job_id(url: str) -> str:
    m = JOB_PATH.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def chips(node: LexborNode) -> dict:
    # chips are tagged like "...careers.jobListings.3.location"
    def chip(name: str) -> str | None:
        return text(node.css_first(f"[data-tina-field$='.{name}']")) or None

    kind = (chip("workplaceType") or "").lower().replace("-", "")
    return {
        "location_raw": chip("location"),
        "employment_type": chip("employmentType"),
        "workplace": WORKPLACES.get(kind),
    }


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    main = tree.css_first("main")
    title = text(main.css_first("h1[data-tina-field$='.title']")) if main else ""
    if not title:
        raise ParseError("no job title")
    body = main.css_first("[data-tina-field$='.description']")
    if body is None:
        raise ParseError("no job description container")
    parts = [body.html]
    why = main.css_first("[data-tina-field$='.whyNoah']")
    if why is not None:
        parts.append(why.html)
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=EMAIL.sub("", "".join(parts)), **chips(main),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("main ul.MuiList-root")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for a in box.css("a[href*='/careers/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a.css_first("h2"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs.append(ParsedJob(external_id=job_id(url), url=url, title=title, **chips(a)))
    if not jobs and box.css_first("li a[href]") is not None:
        raise ParseError("list has links but no jobs")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
