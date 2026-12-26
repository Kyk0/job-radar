"""Parser for Bird's career site (https://bird.com/careers)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"^(?:/[a-z]{2}-[a-z]{2})?/careers/([^/]+)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
NO_JOBS = re.compile(r"\bno (?:(?:open|current|available) )?(?:roles|positions|openings|jobs)\b", re.I)


def text(node: LexborNode | None) -> str:
    # no separator: the site wraps the last letter of a title in its own span
    return " ".join(node.text().split()) if node else ""


def job_id(url: str) -> str | None:
    parts = urlsplit(url)
    m = JOB_PATH.match(parts.path)
    return m.group(1) if m and parts.hostname in ("bird.com", "www.bird.com") else None


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("section#open-roles")
    if box is None:
        raise ParseError("no open roles section")
    jobs: dict[str, ParsedJob] = {}
    for a in box.css("a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        slug = job_id(url)
        if not slug:
            continue
        spans = [c for c in a.iter() if c.tag == "span"]
        if not spans or not text(spans[0]):
            raise ParseError(f"no title for {url}")
        job = ParsedJob(slug, url, text(spans[0]))
        if len(spans) > 1:  # "Full-time / Location"
            kind, sep, place = text(spans[1]).partition(" / ")
            if sep:
                job.employment_type, job.location_raw = kind or None, place or None
            else:
                job.location_raw = kind or None
        jobs[slug] = job
    # links to other domains are skipped, so a list of only those is validly empty
    if not jobs and not box.css("li a[href^='http']") and not NO_JOBS.search(text(box)):
        raise ParseError("open roles section has no jobs and no empty notice")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def description(content: LexborNode) -> str | None:
    # drop the "how to apply" section: it is not job text and holds a contact address
    heading = content.css_first("h2#ready-to-join-us")
    if heading is not None:
        node = heading.next
        while node is not None and node.tag != "h2":
            following = node.next
            node.decompose()
            node = following
        heading.decompose()
    for node in content.css("p, li"):
        if EMAIL.search(node.html or ""):
            node.decompose()
    if not text(content):
        return None
    return EMAIL.sub("", content.html or "")


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    slug = job_id(ctx.url)
    title = text(tree.css_first("main h1"))
    content = tree.css_first("main div[data-prose='jobs']")
    if not slug or not title or content is None:
        raise ParseError("not a job page")
    facts = {text(dt).lower(): text(dt.parent.css_first("dd")) for dt in tree.css("main dl dt")}
    return ParseResult([ParsedJob(
        slug, ctx.url, title,
        location_raw=facts.get("location") or None,
        employment_type=facts.get("employment type") or None,
        description_html=description(content),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
