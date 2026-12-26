import re
from datetime import timedelta
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_RE = re.compile(r"/szczegoly-oferty-pracy[^/?#]*/(\w+)")
WORKPLACE = {"stacjonarn": "onsite", "hybryd": "hybrid", "zdaln": "remote"}


def text(node):
    return " ".join(node.text(separator=" ").split()) if node else ""


def published(value, ctx):
    """The site shows relative dates ("4 dni temu"); count back from the capture time."""
    value = value.lower().replace("opublikowano", "").strip()
    day = ctx.captured_at.replace(hour=0, minute=0, second=0, microsecond=0)
    if value.startswith(("dzisiaj", "dziś")):
        return day
    if value.startswith("wczoraj"):
        return day - timedelta(days=1)
    m = re.match(r"(\d{1,4})?\s*(dni|dzień|tydzień|tygodni|miesiąc|miesięcy)\w*\s+temu", value)
    if m:
        unit = 1 if m[2] in ("dni", "dzień") else 7 if m[2].startswith("ty") else 30
        return day - timedelta(days=int(m[1] or 1) * unit)
    return parse_date(value) if re.match(r"\d{4}-\d\d-\d\d", value) else None


def parse_detail(tree, ctx):
    box = tree.css_first(".pzu_job_offer_details")
    m = JOB_RE.search(ctx.url)
    title = text(box.css_first("h1")) if box else ""
    if not m or not title:
        raise ParseError("not a job page")

    def spec(name):
        return text(box.css_first(f".pzu_job_offer_details__specification-{name} .value"))

    parts = box.css(".pzu_job_offer_details__lead, .pzu_job_offer_details__additional-lead, "
                    ".pzu_job_offer_details__section")
    description = "".join(p.html for p in parts if text(p))
    # never pass on contact e-mails
    description = re.sub(r"(mailto:)?[\w.+-]+@[\w-]+(\.[\w-]+)+", "", description)
    mode = spec("type-of-work").lower()
    return ParseResult([ParsedJob(
        external_id=m[1], url=ctx.url, title=title,
        description_html=description or None,
        location_raw=spec("location") or None,
        workplace=next((v for k, v in WORKPLACE.items() if k in mode), None),
        requisition_id=spec("ref-number") or None,
        published_at=published(spec("period"), ctx),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    boxes = tree.css("[class*='job_offer'], [class*='job-offer']")
    if not boxes:
        raise ParseError("no job list")
    jobs = {}
    for box in boxes:
        for a in box.css("a[href*='szczegoly-oferty-pracy']"):
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            m = JOB_RE.search(url)
            title = text(a)
            if not m or not title or m[1] in jobs:
                continue
            # climb to the card of this one job
            card = a.parent
            while card and "js-job-offer" not in (card.attributes.get("class") or "").split():
                card = card.parent
            job = ParsedJob(m[1], url, title)
            if card:
                job.location_raw = text(card.css_first(".new_job_offers__location")) or None
                job.department = ", ".join(text(b) for b in card.css(".badge")) or None
                job.published_at = published(text(card.css_first(".new_job_offers__date")), ctx)
            jobs[m[1]] = job

    # the career home page shows only the newest offers and links to the full list
    pages = []
    for a in tree.css(".new_job_offers__job-offer-more a[href], [class*='pagination'] a[href]"):
        href = a.attributes.get("href") or ""
        url = urljoin(ctx.url, href)
        if not href.startswith(("#", "javascript:")) and url != ctx.url and (url, "page") not in pages:
            pages.append((url, "page"))
    found = list(jobs.values())
    return ParseResult(found, complete=ctx.page_type == "listing" and not pages,
                       next_urls=pages + [(j.url, "detail") for j in found])
