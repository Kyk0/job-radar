"""Parser for the Sehne (DE) career site (Contao catalog)."""
import html
import json
import re
from urllib.parse import urldefrag, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/karriere/([^/?#]+)", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def clean_title(title: str, region: str = "") -> str:
    if region:
        title = re.sub(rf"\s+in\s+{re.escape(region)}\s*$", "", title)
    # the town in the title may differ from the region column
    title = re.sub(r"\s+in\s+(?!Vollzeit|Teilzeit)[A-ZÄÖÜ][\w.\-]*\s*$", "", title)
    return title.strip()


def employment(value: str) -> str | None:
    found = re.findall(r"Vollzeit|Teilzeit|Minijob|Aushilfe", value)
    return " / ".join(dict.fromkeys(found)) or None


def scrub(markup: str) -> str:
    """Drop contact e-mails and phone numbers from the job text."""
    markup = re.sub(r"<a\b[^>]*href=\"(?:mailto|tel):[^>]*>.*?</a>", "", markup, flags=re.S)
    markup = re.sub(r"[\w.+-]+(?:@|\(at\)|\[at\])[\w-]+(?:\.[\w-]+)+", "", markup)
    return re.sub(r"(?<![\w=\"-])(?:\+49|0)[\d /()-]{6,}\d", "", markup)


def parse_detail(body: bytes, ctx: ParseContext, tree: LexborHTMLParser) -> ParseResult:
    master = tree.css_first("div.job-detail div.ctlg_master")
    if master is None:
        raise ParseError("no job detail")
    location = re.sub(r"^in\s+", "", text(master.css_first(".__intro h2")))
    source = body.decode("utf-8", "replace")
    ld = re.search(r'"@type"\s*:\s*"JobPosting",\s*"title"\s*:\s*("(?:[^"\\\n]|\\.)*")', source)
    ld_title = html.unescape(json.loads(ld.group(1))) if ld else ""
    # JSON-LD appends a second "(m/w/d)"; the h1 is only a generic fallback
    name = re.sub(r"(\(m/w/d\).*?)\s*\(m/w/d\)\s*$", r"\1", ld_title)
    title = clean_title(name or text(master.css_first(".__intro h1")), location)
    if not title:
        raise ParseError("no job title")

    parts = [n.parent.html for n in master.css("div.list") if n.parent is not None]
    parts += [n.html for n in master.css("div.stellendetails")]

    posted = re.search(r'"datePosted"\s*:\s*"([^"]+)"', source)
    kind = employment(ld_title) or employment(title)
    if kind is None:
        m = re.search(r'"employmentType"\s*:\s*"([^"]+)"', source)
        kind = m.group(1) if m else None

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        location_raw=location or None,
        description_html=scrub("".join(parts)) or None,
        published_at=parse_date(posted.group(1)) if posted else None,
        employment_type=kind,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(body, ctx, tree)

    box = tree.css_first("div.mod_catalogUniversalView.jobfinder")
    if box is None:
        raise ParseError("no job list")
    base_node = tree.css_first("base[href]")
    base = urljoin(ctx.url, (base_node.attributes.get("href") or "") if base_node else "")

    jobs: dict[str, ParsedJob] = {}
    teasers = box.css("div.ctlg_teaser")
    for teaser in teasers:
        a = teaser.css_first("a[href]")
        if a is None:
            continue
        url = urljoin(base, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc or "/karriere/" not in url:
            continue
        raw = text(a.css_first(".stelle"))
        region = text(a.css_first(".region"))
        jobs[job_id(url)] = ParsedJob(
            job_id(url), url, clean_title(raw, region),
            location_raw=region or None, employment_type=employment(raw),
        )
    if teasers and not jobs:
        raise ParseError("job entries without job links")

    pages = []
    for a in tree.css("nav.pagination a[href]"):
        url = urldefrag(urljoin(base, a.attributes.get("href") or "")).url
        if url != ctx.url and (url, "page") not in pages:
            pages.append((url, "page"))
    next_urls = [(j.url, "detail") for j in jobs.values()] + pages
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)
