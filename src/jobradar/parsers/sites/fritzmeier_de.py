"""Parser for the Fritzmeier career site (TYPO3)."""
import html
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

CONTACT = re.compile(r"@|\(at\)|mailto|UnCryptMailto|Ansprechpartner|\+49", re.I)
SPECULATIVE = re.compile(r"initiativ\s*-?\s*bewerbung", re.I)


def job_id(url):
    m = re.search(r"/jobangebot/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node):
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_list(tree, ctx):
    box = tree.css_first("div.jobs")
    if box is None:
        raise ParseError("no job list")
    # filter checkboxes map the row codes (location1, area2) to readable labels
    labels = {}
    for f in tree.css("#filter-container div.filter"):
        box_input, label = f.css_first("input"), f.css_first("label")
        if box_input and label:
            labels[box_input.attributes.get("id")] = text(label)
    jobs = {}
    for row in box.css("div.job-row"):
        a = row.css_first("a[href*='/jobangebot/']")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a)
        if not title or SPECULATIVE.search(title):
            continue
        jobs[url] = ParsedJob(
            job_id(url), url, title,
            location_raw=labels.get(row.attributes.get("data-location")),
            employment_type=labels.get(row.attributes.get("data-jobtype")),
        )
    if not jobs and box.css_first("a[href*='/jobangebot/']") is None and box.css("div.job-row[data-location]"):
        raise ParseError("job rows without links")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def json_ld(tree):
    for script in tree.css("script[type='application/ld+json']"):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def description(content):
    """The blocks between the heading and the application/contact part."""
    parts = []
    started = False
    node = content.child
    while node is not None:
        tag, words = node.tag, text(node)
        css = node.attributes.get("class") or ""
        if tag in ("h2", "h3", "h4") and re.match(r"(Über |Haben wir Ihr Interesse)", words):
            break
        if tag == "div" and re.search(r"\b(contact|ce)\b", css):
            break
        if tag in ("h2", "h3", "h4", "p", "ul", "ol", "div", "table"):
            started = True
        if started and tag not in ("script", "style", "-text") and not CONTACT.search(node.html or ""):
            parts.append(node.html)
        node = node.next
    return "\n".join(parts).strip() or None


def parse_detail(tree, ctx):
    content = tree.css_first("div.ce.job")
    if content is None:
        raise ParseError("no job content")
    title = text(content.css_first("h1"))
    if not title:
        raise ParseError("no job title")
    data = json_ld(tree)
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=description(content))

    place = data.get("jobLocation")
    if isinstance(place, dict) and isinstance(place.get("address"), dict):
        job.location_raw = html.unescape(place["address"].get("addressLocality") or "") or None
    if not job.location_raw:
        head = text(content.css_first("span")).replace("zurück", "")
        if " / " in head:
            job.location_raw = head.split(" / ", 1)[1].strip() or None

    kind = data.get("employmentType")
    if isinstance(kind, list):
        kind = ", ".join(kind)
    job.employment_type = kind or None

    published = parse_date(data.get("datePosted"))
    # some pages carry a date in the future, which cannot be the publication date
    if published and published.date() <= ctx.captured_at.date():
        job.published_at = published

    m = re.search(r"Job\s*ID:\s*([\w-]+)", text(content))
    if m:
        job.requisition_id = m.group(1)
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
