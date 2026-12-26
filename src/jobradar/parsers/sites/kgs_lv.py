"""Parser for the Kurzemes Gaļsaimnieks (kgs.lv) vacancy blog."""
import re
from urllib.parse import urljoin, urlsplit

from dateutil import parser as dateparser
from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
# the advert itself is an image; its only text is this placeholder, sometimes followed by the place
STUB = re.compile(r"^Jauna vakance\b[\s:,–-]*(.{0,60}?)[\s.!]*$", re.IGNORECASE)
LEAD = re.compile(r"^(aicinām|meklējam)\s+(darbā\s+)?", re.IGNORECASE)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/b/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def split_title(heading: str, summary: str) -> tuple[str, str | None]:
    """Drop the 'we invite to work' lead-in and the place repeated from the stub."""
    title = LEAD.sub("", heading).strip()
    m = STUB.match(summary)
    place = m.group(1).strip() if m else ""
    if place and title.endswith(" " + place):
        return title[: -len(place)].rstrip(" ,–-"), place
    return title, None


def date(node: LexborNode | None):
    value = text(node)
    if not re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", value):
        return None
    return parse_date(dateparser.parse(value, dayfirst=True).isoformat())


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        post = tree.css_first("div.singlePost")
        heading = text(post.css_first("h1")) if post else ""
        if not heading:
            raise ParseError("no job post")
        parts = [n for n in post.css("div.contentText") if text(n)]
        summary = " ".join(text(n) for n in parts)
        title, place = split_title(heading, summary)
        description = None if STUB.match(summary) else "".join(n.html for n in parts)
        return ParseResult([ParsedJob(
            external_id=job_id(ctx.url), url=ctx.url, title=title, location_raw=place,
            description_html=description or None,
            published_at=date(post.css_first(".postInfoText span")),
        )], complete=False)

    box = tree.css_first("div.module.blog")
    if box is None:
        raise ParseError("no vacancy list")
    posts = box.css("li.post")
    jobs = []
    for post in posts:
        a = post.css_first("a.title[href]")
        if a is None:
            raise ParseError("post without a title link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title, place = split_title(text(a), text(post.css_first(".shortDescription")))
        jobs.append(ParsedJob(job_id(url), url, title, location_raw=place,
                              published_at=date(post.css_first(".date"))))
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
