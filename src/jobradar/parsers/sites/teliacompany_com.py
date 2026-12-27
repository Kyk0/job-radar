"""Parser for the Telia Company open positions pages."""
import re
from datetime import timedelta
from urllib.parse import unquote, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

JOB_PATH = re.compile(r"/careers/open-positions/[^/?#]*_(\d+(?:-\d+)?)/?$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"\+\d[\d ()-]{6,}\d|(?<![\d-])(?:\d{3} \d{2} \d{3}|\d{2} \d{2} \d{2} \d{2}|"
                   r"0\d{1,3}[- ]?\d{2,3} ?\d{2} ?\d{2,3})(?![\d-])")
INTRO = re.compile(r"((?:I[’']m|I am|My name is|Jag heter|Jeg heter)\s+(?:<[^>]+>)*)"
                   r"[A-ZÅÄÖÆØ][\w-]+(?:\s+[A-ZÅÄÖÆØ][\w-]+)+")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def scrub(markup: str, names: list[str]) -> str:
    """Remove contact persons, emails and phones, which sit inside ordinary job text."""
    markup = markup.replace("&nbsp;", " ").replace("\xa0", " ")
    markup = re.sub(r"<a\b[^>]*href=\"(?:mailto|tel):[^>]*>.*?</a>", "", markup, flags=re.S)
    emails = EMAIL.findall(markup)
    markup = INTRO.sub(r"\1…", PHONE.sub("", EMAIL.sub("", markup)))
    people = [n.split() for n in names] + [unquote(e).split("@")[0].split(".") for e in emails]
    for parts in people:
        parts = [re.escape(p) for p in parts if len(p) > 1]
        if len(parts) > 1:
            pattern = r"\s+(?:\w\.?\s+)?".join(parts)
            markup = re.sub(pattern, "…", markup, flags=re.I)
    return markup


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("div.job-ad-preview__content")
    title = text(tree.css_first("div.job-ad-preview__header h1"))
    if content is None or not title:
        raise ParseError("no job ad")
    facts = {}
    for p in content.css("div.job-ad-preview__details-item p"):
        key, _, value = text(p).partition(":")
        facts[key.strip().lower()] = value.strip()

    posted = None
    ago = re.search(r"Posted\s+(\d+|a|an|one)\s+day|Posted\s+(today|yesterday)",
                    text(tree.css_first("div.job-ad-preview__header-left")), re.I)
    if ago:
        if ago.group(1):
            days = int(ago.group(1)) if ago.group(1).isdigit() else 1
        else:
            days = 0 if ago.group(2).lower() == "today" else 1
        day = ctx.captured_at - timedelta(days=days)
        posted = day.replace(hour=0, minute=0, second=0, microsecond=0)

    for node in content.css("div.job-ad-preview__details, hr, span.job-ad-preview__body"):
        node.decompose()
    body = ""
    if text(content):
        body = scrub(content.inner_html or "", [facts.get("hiring manager", "")]).strip()

    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=body or None,
                    location_raw=facts.get("location") or None,
                    requisition_id=facts.get("job id") or None, published_at=posted)
    pay = re.search(r"salary[^.]{0,80}?(\d{3,}(?: \d{3})?)\s*[-–]\s*(\d{3,}(?: \d{3})?)\s*(EUR|SEK|NOK|DKK|€)",
                    text(content), re.I)
    if pay:
        job.salary_min, job.salary_max = (float(pay.group(i).replace(" ", "")) for i in (1, 2))
        job.salary_currency = pay.group(3).upper().replace("€", "EUR")
        if re.search(r"monthly|per month", text(content), re.I):
            job.salary_period = "month"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.ad-list")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for card in box.css("div.job-list-item__content-wrapper"):
        a = card.css_first("h3 a[href]")  # only the mobile copy of each card has a link
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        job = ParsedJob(job_id(url), url, text(a),
                        department=text(card.css_first("[data-testid='purpur-card-overline']")) or None)
        for p in card.css("p"):
            line = text(p)
            date = re.search(r"Posted\s+(\d{4}-\d{2}-\d{2})", line)
            if date:
                job.published_at = parse_date(date.group(1))
            elif p.attributes.get("data-testid") is None and "Closing Date" not in line:
                job.location_raw = job.location_raw or line or None
        jobs[job.external_id] = job
    if not jobs and box.css_first("div.job-list-item__content-wrapper"):
        raise ParseError("job cards without links")
    # The pager is made of buttons with no URLs, so further pages cannot be linked.
    pages = tree.css("[data-testid='purpur-pagination-page-selector-select'] option")
    return ParseResult(list(jobs.values()), complete=len(pages) <= 1,
                       next_urls=[(j.url, "detail") for j in jobs.values()])
