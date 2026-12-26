"""Parser for the Metzler Bank career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"^(?:/de)?/karriere/offene-stellen/([^/]+)/?$")


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def employment(title: str) -> str | None:
    found = re.findall(r"\b(Festanstellung|Vollzeit|Teilzeit|befristet(?: bis \w+ \d{4})?)\b", title)
    return ", ".join(found) or None


def description(tree: LexborHTMLParser) -> str:
    parts = []
    for block in tree.css("div.overflow-visible.py-6"):
        # every text is in the page twice (desktop and mobile); take the mobile copy
        body = block.css_first('div[class="lg:hidden"] div.rich-text')
        if body is None:
            continue
        # drop the paragraphs naming the contact person
        for node in body.css("p, li"):
            if re.search(r"@|Kontaktieren|Ansprechpartner(?:in)? ist|Fragen\?|\+49", text(node)):
                node.decompose()
        heading = block.css_first("h1, h2, h3")
        if heading is not None:
            parts.append(f"<h3>{heading.inner_html}</h3>")
        parts.append(body.inner_html.strip())
    return "\n".join(parts)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    hero = tree.css_first("section[data-hero-section]")
    title = text(hero.css_first("h1")) if hero else ""
    if not title:
        raise ParseError("no job title")
    content = description(tree)
    # an intact job page has the application button, even if the advert has no text
    if not content and tree.css_first("a[href*='vacId=']") is None:
        raise ParseError("no job text")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=content or None,
        department=text(hero.css_first("div.rich-text")) or None,
        employment_type=employment(title),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    if tree.css_first("[id$='-content-professionals']") is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    empty_tab = False
    for box in tree.css("[id$='-content-professionals'], [id$='-content-students']"):
        links = box.css("article a[href]")
        empty_tab = empty_tab or not links
        for a in links:
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            parts = urlsplit(url)
            if parts.netloc != urlsplit(ctx.url).netloc or not JOB_PATH.match(parts.path):
                continue
            title = text(a.css_first("h2"))
            city = a.css_first("h2")
            city = city.parent.css_first("div.text-sm") if city else None
            jobs[job_id(url)] = ParsedJob(
                job_id(url), url, title,
                location_raw=text(city) or None, employment_type=employment(title),
            )
    found = list(jobs.values())
    # the inactive tab is sent without content, so its jobs cannot be seen here
    return ParseResult(found, complete=not empty_tab,
                       next_urls=[(j.url, "detail") for j in found])
