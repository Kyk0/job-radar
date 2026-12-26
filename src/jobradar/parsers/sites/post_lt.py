"""Parser for the Lietuvos paštas career site (post.lt/lt/karjera)."""
import re
from urllib.parse import unquote, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# trailing "(City)"; gender marks "(-ė)" and contract notes are not cities
CITY = re.compile(r"\s*\(\s*([A-ZĄČĘĖĮŠŲŪŽ](?:(?!sutart)[^()])*)\)\s*$")
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|mailto:|tel:|\+\s?370[\d\s()-]{6,}|\b8[\s-]?6\d{2}[\s-]?\d{5}\b")


def job_id(url: str) -> str:
    # the last slug alone may be truncated, so keep both path segments
    m = re.search(r"/karjera/([^?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return unquote(m.group(1).strip("/"))


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator="").split()) if node else ""


def description(box: LexborNode) -> str:
    for node in box.css("form, script, style, .webform-ajax-form-wrapper"):
        node.decompose()
    # drop the "send your CV" paragraph and any other contact details
    for node in box.css("p, li"):
        if CONTACT.search(node.html or ""):
            node.decompose()
    return box.html or ""


def salary(plain: str) -> dict:
    m = re.search(r"užmokes\w*[^0-9]{0,40}?(\d[\d ]*(?:[.,]\d+)?)(?:\s*(?:iki|[-–—])\s*(\d[\d ]*(?:[.,]\d+)?))?\s*(?:Eur|€)",
                  plain, re.I)
    if not m:
        return {}
    low, high = (float(v.replace(" ", "").replace(",", ".")) if v else None for v in m.groups())
    before = plain[m.start():m.start(1)].lower()
    if high is None:
        if re.search(r"\biki\b", before):
            low, high = None, low
        elif not re.search(r"\bnuo\b", before):
            high = low
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR",
            "salary_period": "hour" if (low or high) < 100 else "month"}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("main#main h1"))
    box = None
    # the job text is in the first block after the one holding the heading
    for row in tree.css("main#main div.container-sm > div.row"):
        if row.css_first("h1") is None:
            box = row
            break
    if not title or box is None:
        raise ParseError("no job title or text")
    body_html = description(box)
    plain = " ".join(box.text(separator="").split())
    place = re.search(r"Darbo vieta\s*[–—:-]\s*(.+)", box.text(separator=""))
    contract = re.search(r"Darbo sutartis\s*[–—:-]\s*(neterminuota|terminuota)", plain, re.I)
    stamp = tree.css_first("main#main .news-page-title time")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, description_html=body_html,
        location_raw=(" ".join(place.group(1).split()).rstrip(".;, ") or None) if place else None,
        employment_type=contract.group(1).lower() if contract else None,
        published_at=parse_date(stamp.attributes.get("datetime")) if stamp else None,
        **salary(plain),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#karjera_offers")
    if box is None:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    # all jobs are in the HTML; "show more" only reveals them in the browser
    for a in box.css("a.career-job-link[href]"):
        url = urljoin(ctx.url, (a.attributes.get("href") or "").strip())
        if "/karjera/" not in urlsplit(url).path:
            continue
        title = text(a.css_first(".career-job-title"))
        city = CITY.search(title)
        if city:
            title = title[:city.start()].strip()
        jobs[url] = ParsedJob(job_id(url), url, title,
                              location_raw=city.group(1).strip() if city else None)
    if not jobs and box.css_first(".career-job-item a[href]"):
        raise ParseError("vacancy items not recognised")
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])
