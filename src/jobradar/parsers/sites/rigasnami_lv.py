"""Parser for the Rīgas nami (LV) vacancy pages."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# The standing "didn't find a fitting vacancy? write to us" entry is not an open job.
GENERAL = re.compile(r"^pievienojies\b.*kolekt[īi]v|neatradi\s+piemērotu\s+vakanci", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+371[\s-]*)?\b[26]\d{3}[\s-]?\d{4}\b")
# Selection committee members are listed by name in board member competitions.
PERSON = re.compile(r"^\s*(?:[-–•]\s*[A-ZĀČĒĢĪĶĻŅŠŪŽ][a-zāčēģīķļņšūž]+[\s-]+[A-ZĀČĒĢĪĶĻŅŠŪŽ]"
                    r"|Komisiju vada\b)")
SALARY = re.compile(r"(?:mēnešalg|atlīdzīb|atalgojum|\balg[au])[^.;]{0,80}?"
                    r"(\d{1,3}(?:[ \u00a0]\d{3})+|\d{3,6})(?:,\d\d)?\s*(?:EUR|€|eiro)", re.I)


def clean(value: str) -> str:
    return " ".join(value.split())


def job_id(url: str) -> str:
    # The trailing number is the record id; the slug may change when a title is edited.
    m = re.search(r"/vakances/(?:[^/?#]*-)?(\d+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.vacancies-open")
    title = box.css_first("div.title") if box else None
    content = box.css_first(".ck_content") if box else None
    if title is None or content is None:
        raise ParseError("no job text")
    for node in content.css("p, li"):
        if PERSON.search(node.text()):
            node.decompose()
    text = clean(content.text(separator=" "))
    job = ParsedJob(job_id(ctx.url), ctx.url, clean(title.text(separator=" ")))
    if text:  # image-only adverts keep an empty description
        job.description_html = PHONE.sub("", EMAIL.sub("", content.html))
    if re.search(r"darba\s+vieta?\b[^.;]{0,20}?\bRīg[aā]", text, re.I):
        job.location_raw = "Rīga"
    m = SALARY.search(text)
    if m:
        job.salary_min = job.salary_max = float(re.sub(r"\s", "", m.group(1)))
        job.salary_currency = "EUR"
        job.salary_period = "month"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.wrapper.vacancies")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = []
    for section in box.css("section"):
        a = section.css_first("a.title[href]")
        if a is None:
            continue
        title = clean(a.text(separator=" "))
        teaser = section.css_first(".ck_content")
        if GENERAL.search(title) or (teaser and GENERAL.search(clean(teaser.text(separator=" ")))):
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs.append(ParsedJob(job_id(url), url, title))
    pages = [urljoin(ctx.url, a.attributes.get("href") or "") for a in tree.css(".pagination a[href]")]
    next_urls = [(u, "page") for u in dict.fromkeys(pages) if u.split("#")[0] != ctx.url]
    next_urls += [(j.url, "detail") for j in jobs]
    return ParseResult(jobs, next_urls=next_urls)
