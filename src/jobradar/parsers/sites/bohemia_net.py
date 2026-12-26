"""Parser for Bohemia Interactive careers (careers.bohemia.net)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"^/(?:[a-z]{2}/)?open-positions/([^/]+)/?$")
TYPES = {"FULL_TIME": "Full-time", "PART_TIME": "Part-time", "CONTRACT": "Contract",
         "INTERNSHIP": "Internship", "TEMPORARY": "Temporary", "FREELANCE": "Freelance"}


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def contract_types(tree: LexborHTMLParser) -> dict[str, str]:
    """slug -> employment type, from the React Router data stream.

    The stream is a flat JSON array; objects are {"_<key index>": <value index>}.
    """
    out: dict[str, str] = {}
    for script in tree.css("script"):
        m = re.search(r'streamController\.enqueue\((".*")\)', script.text(), re.S)
        if not m:
            continue
        try:
            data = json.loads(json.loads(m.group(1)))
        except ValueError:
            continue  # later chunks are not plain JSON
        if not isinstance(data, list):
            continue
        for item in data:
            if not isinstance(item, dict):
                continue
            row = {}
            for key, ref in item.items():
                if key[1:].isdigit() and isinstance(ref, int) and 0 <= ref < len(data):
                    row[data[int(key[1:])]] = data[ref]
            slug, kind = row.get("slug"), row.get("contractType")
            if isinstance(slug, str) and isinstance(kind, str):
                out[slug] = TYPES.get(kind, kind.replace("_", " ").capitalize())
    return out


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    m = JOB_PATH.match(urlsplit(ctx.url).path)
    if not m:
        raise ParseError(f"no job id in {ctx.url}")
    crumbs = tree.css("h1")
    content = tree.css_first("div.prose-editor")
    if not crumbs or content is None:
        raise ParseError("no job title or text")
    trail = tree.css("ol li span")
    title = text(trail[-1]) if trail else ""
    if not title:
        raise ParseError("no job title")
    labels = tree.css("span.careers-position-info-label")
    location = text(tree.css_first("span.careers-position-info-label.line-clamp-1"))
    return ParseResult([ParsedJob(
        external_id=m.group(1), url=ctx.url, title=title,
        description_html=content.html if text(content) else None,
        location_raw=location or None,
        department=(text(labels[1]) or None) if len(labels) >= 3 else None,
        employment_type=contract_types(tree).get(m.group(1)),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    heading = tree.css_first("h2#positions-list")
    if heading is None:
        raise ParseError("no position list")
    box = heading.parent
    types = contract_types(tree)
    jobs: dict[str, ParsedJob] = {}
    for a in box.css("a[href]"):  # every job appears twice: mobile and desktop layout
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        m = JOB_PATH.match(parts.path)
        title = text(a.css_first("h3"))
        if not m or not title or parts.netloc != urlsplit(ctx.url).netloc:
            continue
        slug = m.group(1)
        job = jobs.setdefault(slug, ParsedJob(slug, url, title, employment_type=types.get(slug)))
        # desktop columns: position, project, discipline, location
        columns = [n for n in a.iter() if "col-span" in (n.attributes.get("class") or "")]
        if len(columns) == 4:
            job.department = text(columns[2]) or None
            job.location_raw = text(columns[3]) or None
    if not jobs and not re.search(r"(?i)\bno (open |matching )?(positions|jobs|vacancies|results)\b", text(box)):
        raise ParseError("no jobs found and no empty-list message")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
