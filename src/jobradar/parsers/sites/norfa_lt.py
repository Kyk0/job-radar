"""Parser for the Norfa (LT) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, number

VERSION = "1"

LABELS = ("pareigos", "darbo vieta", "adresas", "galioja iki")
EMAIL = re.compile(r"[\w.+-]+(?:@|\s*\(eta\)\s*)[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w.,])(?:\+\s?370|8[\s\-(]{0,2}(?=[3-7]))(?:[\s\-()]*\d){7,8}(?!\d)")
# "1500 - 2500 €/mėn.", "nuo 1200 €", "7,5 €/val."
AMOUNT = r"(\d{1,2}[ \xa0]\d{3}(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
SALARY = re.compile(
    rf"{AMOUNT}(?:\s*(?:€|Eur)?\s*(?:[-–—]|iki)\s*{AMOUNT})?\s*(?:€|Eur\b)(?:\s*/\s*(mėn|val))?",
    re.I)


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/karjera/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def salary(content: str) -> dict:
    # only amounts in a sentence about pay, not e.g. bonuses or vouchers
    start = re.search(r"atlyginim|darbo užmokes", content, re.I)
    m = SALARY.search(content, start.start(), start.start() + 150) if start else None
    if not m:
        return {}
    low, high = (number(re.sub(r"\s", "", v).replace(",", ".")) if v else None
                 for v in m.group(1, 2))
    if high is None:
        before = content[start.start():m.start()].lower()
        if re.search(r"\biki\b", before):
            low, high = None, low
        elif not re.search(r"\bnuo\b", before):
            high = low
    period = "hour" if (m.group(3) or "").lower() == "val" else "month"
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR",
            "salary_period": period}


def detail(tree, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.c-career-detailed")
    content = box.css_first("div.c-main-content") if box else None
    if content is None:
        raise ParseError("no job text")
    fields = {}
    for h3 in content.css("h3"):
        label = text(h3).rstrip(":").strip().lower()
        if label not in LABELS:
            continue
        value = h3.next
        while value is not None and value.tag == "-text" and not value.text().strip():
            value = value.next
        if value is not None and value.tag == "p":
            fields[label] = text(value)
            value.decompose()
        h3.decompose()
    for node in content.css("script, style, form, .__cf_email__, a[href^='mailto:'], "
                            "a[href^='tel:'], a[href*='email-protection']"):
        node.decompose()
    # the heading is "<title> <street address>"; "Pareigos" may name a slightly different role,
    # so it is used only when the address can't be cut off the heading
    heading = text(box.css_first("h1"))
    street = fields.get("adresas", "").split(",")[0]
    cut = heading.lower().find(street.lower()) if street else -1
    title = heading[:cut].strip(" ,-–") if cut > 0 else fields.get("pareigos") or heading
    if not title:
        raise ParseError("no job title")
    description = PHONE.sub("", EMAIL.sub("", content.inner_html or "")).strip()
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        location_raw=fields.get("adresas") or None,
        department=fields.get("darbo vieta") or None,
        description_html=description if text(content) else "",
        **salary(text(content)),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    table = tree.css_first("table.c-data-table")
    if table is None:
        raise ParseError("no vacancy table")
    jobs = {}
    for row in table.css("tr"):
        cells = row.css("td")
        if not cells:
            continue
        a = row.css_first("a[href]")
        if a is None:
            if len(cells) > 1:
                raise ParseError("vacancy row without a link")
            continue  # a single cell is a "no jobs" notice
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=text(a),
            location_raw=(text(cells[1]) if len(cells) > 1 else "") or None,
            department=(text(cells[2]) if len(cells) > 2 else "") or None,
        )
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
