"""Billerud (SE) career site: vacancy table and job pages."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# e-mail addresses and phone numbers (ISO dates do not match)
PERSONAL = re.compile(r"[\w.+-]+\s?(@|\(at\))\s?[\w-]+\.\w+|(\+\d|\b0\d)[\d\s()\u00a0–-]{6,}\d")
CONTACT_HEADING = re.compile(r"^(contact|kontakt|yhteyst|yhteyshenk)", re.I)


def query(url: str, key: str) -> str | None:
    return (parse_qs(urlsplit(url).query).get(key) or [None])[0]


def job_id(url: str) -> str:
    pid = query(url, "pid")
    if not pid:
        raise ParseError(f"no job id in {url}")
    return pid


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def description(box: LexborNode) -> str | None:
    for node in box.css("h1, .oneliner, .apply, .about, form, script, style"):
        node.decompose()
    for node in box.css("p, li"):
        if PERSONAL.search(node.text()):
            node.decompose()
    parts, in_contact = [], False
    for node in box.iter(include_text=True):
        if node.tag in ("h2", "h3"):
            in_contact = bool(CONTACT_HEADING.match(text(node)))
        # the whole contact section names the recruiting managers
        if in_contact or node.tag == "-comment":
            continue
        if node.tag == "-text" and PERSONAL.search(node.text()):
            continue
        parts.append(node.html or "")
    out = "".join(parts).strip()
    return out if LexborHTMLParser(out).text().strip() else None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.contentpage-mainbody")
    title = text(box.css_first("h1")) if box else ""
    if not title:
        raise ParseError("no job text")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        requisition_id=query(ctx.url, "vid"), description_html=description(box),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    table = tree.css_first("div.vacancies table")
    if table is None:
        raise ParseError("no vacancy table")
    jobs: dict[str, ParsedJob] = {}
    for row in table.css("tr"):
        a = row.css_first("a[href*='pid=']")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        cells = row.css("td")
        location = text(cells[1]) if len(cells) > 1 else ""
        jobs.setdefault(job_id(url), ParsedJob(
            external_id=job_id(url), url=url, title=text(a),
            location_raw=location or None, requisition_id=query(url, "vid"),
        ))
    # rows without job links mean the markup changed, not that there are no jobs
    if not jobs and table.css_first("tbody a[href]"):
        raise ParseError("unrecognised job links")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
