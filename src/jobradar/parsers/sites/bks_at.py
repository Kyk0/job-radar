"""Parser for the BKS Bank (AT) career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_PATH = re.compile(r"^/karriere/stellenangebote/([^/]+)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+43|\b0)[\d ()/-]{7,}\d")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def job_posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def labelled(tree: LexborHTMLParser, label: str) -> LexborNode | None:
    """The block that starts with a small caption such as 'Adresse'."""
    for caption in tree.css("main div.text-s"):
        if text(caption) == label:
            return caption.parent
    return None


def value(tree: LexborHTMLParser, label: str) -> str:
    box = labelled(tree, label)
    return text(box.css_first("div.font-bold")) if box else ""


def description(tree: LexborHTMLParser) -> str:
    # The advert is the CMS text block(s); the boxed one holds the generic application notes.
    parts = [n for n in tree.css("main div[id].flex.flex-col.gap-4")
             if "shadow-outline" not in (n.attributes.get("class") or "")]
    out = []
    for part in parts:
        for link in part.css("a[href^='mailto:'], a[href^='tel:']"):
            link.decompose()
        out.append(part.html)
    return PHONE.sub("", EMAIL.sub("", "".join(out)))


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    data = job_posting(tree)
    title = text(tree.css_first("main h1")) or " ".join(str(data.get("title") or "").split())
    if not title:
        raise ParseError("no job title")

    location = None
    address = labelled(tree, "Adresse")
    if address:
        lines = [text(d) for d in address.css("div:not(.text-s):not(.font-bold)")
                 if d.mem_id != address.mem_id]
        location = next((line for line in lines if line), None)

    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        location_raw=location, description_html=description(tree),
        department=value(tree, "Berufsfeld") or None,
        employment_type=data.get("employmentType") or None,
        published_at=parse_date(data.get("datePosted")),
    )
    salary = re.search(r"EUR\s*(\d{1,3}(?:\.\d{3})+|\d+)", value(tree, "Jahresbruttogehalt"))
    if salary:
        job.salary_min = float(salary.group(1).replace(".", ""))
        job.salary_currency = "EUR"
        job.salary_period = "year"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("main ul.flex.flex-col.w-full")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("li a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        if parts.netloc != urlsplit(ctx.url).netloc or not JOB_PATH.match(parts.path):
            continue
        # Columns: title, then (branch name, address) and the working-time badge.
        title = text(a.css_first("div.underline"))
        if not title:
            raise ParseError(f"no title for {url}")
        jobs[url] = ParsedJob(
            job_id(url), url, title,
            location_raw=text(a.css_first("div.flex-col.gap-2\\.5")) or None,
            employment_type=text(a.css_first("div.bg-teaser")) or None,
        )
    if not jobs and box.css_first("li a[href]"):
        raise ParseError("job list has links but no jobs")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
