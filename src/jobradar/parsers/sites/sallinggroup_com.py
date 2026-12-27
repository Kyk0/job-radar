"""Salling Group (DK): server-rendered Nuxt career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

JOB_PATH = re.compile(r"^/job/ledige-stillinger/([^/]+)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
# a country prefix, or a phone word followed by digits
PHONE = re.compile(r"(\+\s?\d{2}|\b(tlf|telefon|mobil|tel|phone)\b\.?\s*(nr\.?)?\s*:?)[\s()/-]*\d(?:[\s()/-]*\d){6,}", re.I)


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def scrub(markup: str) -> str:
    """Drop whole blocks that hold an email or phone, since the contact's name sits next to them."""
    tree = LexborHTMLParser(markup)
    for node in tree.css("p, li"):
        content = node.text(separator=" ")
        if EMAIL.search(content) or PHONE.search(content) or node.css_first("a[href^='mailto:'], a[href^='tel:']"):
            node.decompose()
    out = tree.body.inner_html if tree.body else ""
    return PHONE.sub("", EMAIL.sub("", out)).strip()


def job_data(tree: LexborHTMLParser) -> dict:
    """The job record in the Nuxt payload, where every value is an index into one flat list."""
    script = tree.css_first("script#__NUXT_DATA__")
    if script is None:
        return {}
    try:
        data = json.loads(script.text())
    except ValueError:
        return {}
    for item in data:
        if isinstance(item, dict) and {"applicationLink", "published", "title"} <= item.keys():
            return {k: data[v] for k, v in item.items() if isinstance(v, int) and 0 <= v < len(data)}
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    section = tree.css_first(".job-details-section")
    content = tree.css_first("main div.ui-text")
    if section is None or content is None:
        raise ParseError("no job on page")
    facts = {}
    for box in section.css(".job-detail"):
        label = box.css_first("p")
        value = label.next if label else None
        while value is not None and value.tag == "-text":
            value = value.next
        facts[text(label)] = text(value)
    data = job_data(tree)
    kind = data.get("employmentType")
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=text(section.css_first("h1")),
        description_html=scrub(content.inner_html) or None,
        location_raw=facts.get("Arbejdsplads") or None,
        employment_type=kind if isinstance(kind, str) and kind else None,
        requisition_id=facts.get("Job-ID") or None,
        published_at=parse_date(data.get("published")),
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    counter = None
    for p in tree.css("main p"):
        m = re.fullmatch(r"([\d.,]+) (resultater|resultat|results?)", text(p))
        if m:
            counter, total = p, int(re.sub(r"\D", "", m.group(1)))
            break
    if counter is None:
        raise ParseError("no job list")
    box = counter.parent.parent

    jobs = {}
    for a in box.css("h4 a[href*='/job/ledige-stillinger/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        info = a.parent.parent  # title and address; its siblings are category, city, hours
        cells = [n for n in info.parent.iter() if n.tag == "div"]
        after = cells[next(i for i, n in enumerate(cells) if n.css_first("h4")) + 1:]
        address = text(info.css_first("p"))
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=text(a),
            location_raw=address or (text(after[1]) if len(after) > 1 else None) or None,
            department=(text(after[0]) if after else None) or None,
            employment_type=(text(after[2]) if len(after) > 2 else None) or None,
        )
    if total and not jobs:
        raise ParseError("jobs are counted but none were found")
    found = list(jobs.values())
    # Further jobs load through a "load more" button, with no page address to follow.
    return ParseResult(found, complete=len(found) >= total, expected_count=total,
                       next_urls=[(j.url, "detail") for j in found])
