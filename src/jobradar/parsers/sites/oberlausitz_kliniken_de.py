"""Parser for the Oberlausitz-Kliniken career site."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_URL = re.compile(r"/stellenangebote/(\d+)/?(?:[?#]|$)")
CONTACT = re.compile(r"\b(?:Herrn?|Frau|Dr\.|Prof\.|Ansprechpartner\w*)(?!\w)|[Tt]elefon|tel:|mailto:|@|\(0\d{3,4}\)")
# sentence end or line break, but not after titles and initials ("Dr. med. U. Name")
SPLIT = re.compile(r"(<br\s*/?>|(?<=[.!?])(?<!Dr\.)(?<!med\.)(?<!Prof\.)(?<!Dipl\.)(?<!\b[A-ZÄÖÜ]\.)\s+(?=[A-ZÄÖÜ]))")


def job_id(url: str) -> str:
    m = JOB_URL.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def clean(value: str) -> str:
    return " ".join(value.split())


def employment(text: str) -> str | None:
    if re.search(r"Voll-?\s*(?:oder|und|/)\s*Teilzeit|Teil-?\s*(?:oder|und|/)\s*Vollzeit", text):
        return "Vollzeit oder Teilzeit"
    return None


def scrub(block: str) -> str:
    """Drop the sentences naming a contact person, phone or email."""
    def fix(m: re.Match) -> str:
        if not CONTACT.search(m.group(2)):
            return m.group(0)
        kept = "".join(p for p in SPLIT.split(m.group(2)) if p and not CONTACT.search(p))
        return m.group(1) + kept + m.group(3)

    return re.sub(r"(<(?:p|li)\b[^>]*>)(.*?)(</(?:p|li)>)", fix, block, flags=re.S)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    h1 = tree.css_first("main h1")
    blocks = tree.css("main div.csc-frame-default")
    if h1 is None or not blocks:
        raise ParseError("no job title or text")
    title = re.sub(r"^Stellenangebot\s+", "", clean(h1.text()))
    description = scrub("".join(b.html for b in blocks))
    text = clean(" ".join(b.text(separator=" ") for b in blocks))
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=description,
                    employment_type=employment(text))
    place = blocks[0].css_first("p strong")
    if place and "Für den Standort" in text:
        job.location_raw = clean(place.text()) or None
    ref = re.search(r"Referenznummer:\s*([\w/-]+)", text)
    if ref:
        job.requisition_id = ref.group(1)
    pay = re.search(r"ab (\d[\d.]*,\d\d) € brutto bis (\d[\d.]*,\d\d) €", text)
    if pay:
        job.salary_min, job.salary_max = (float(v.replace(".", "").replace(",", ".")) for v in pay.groups())
        job.salary_currency = "EUR"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("main div#accordion")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for card in box.css("div.card"):
        head = card.css_first(".card-header")
        department = re.sub(r"\s*\(\d+\)$", "", clean(head.text())) if head else None
        for li in card.css("ul.stellangebote li"):
            a = li.css_first("a[href]")
            if a is None:
                continue
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            if not JOB_URL.search(url):
                continue
            job = ParsedJob(job_id(url), url, clean(a.text()), department=department or None)
            info = clean(li.text(separator=" "))
            m = re.search(r"Standort:\s*(.*?)\s*(?:,\s*Referenznummer:\s*(\S*))?$", info)
            if m:
                job.location_raw = m.group(1) or None
                job.requisition_id = m.group(2) or None
            jobs.setdefault(job.external_id, job)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
