"""Parser for the career site of Hutní montáže (hutni-montaze.cz)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# e-mail or phone: the whole paragraph holding it is a contact line
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|\+420(?:\s*\d{3}){3}|\b\d{3}\s\d{3}\s\d{3}\b(?!\s*Kč)")
# "Kontaktní osoba: ..." lines may name a person without any e-mail or phone
PERSON = re.compile(r"kontaktní osoba|\b(Ing|Mgr|Bc)\.\s", re.I)
AMOUNT = r"(\d{1,3}(?:[ .]?\d{3})+)"
SALARY = re.compile(AMOUNT + r"(?:\s*,-)?(?:\s*Kč)?\s*(?:[-–—]|až)\s*" + AMOUNT + r"(?:\s*,-)?\s*Kč", re.I)


def clean(value: str) -> str:
    return " ".join(value.split())


def job_id(url: str) -> str:
    slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def parse_detail(tree: LexborHTMLParser, url: str) -> ParseResult:
    title = tree.css_first("main h1")
    content = tree.css_first("main section.articles div.row.padding__fix--bottom--m > div")
    if title is None or content is None:
        raise ParseError("no job title or text")
    # application form and "back" buttons live inside the text column
    for node in content.css("div.row, form, a.btn, script, style"):
        node.decompose()
    content.unwrap_tags(["span"])
    for node in content.css("p, li, h2, h3, h4"):
        value = clean(node.text())
        if CONTACT.search(value) or PERSON.search(value):
            node.decompose()
    text = clean(content.text(separator=" "))
    # contacts outside paragraphs
    html = CONTACT.sub("", content.inner_html).strip()

    job = ParsedJob(external_id=job_id(url), url=url, title=clean(title.text()),
                    description_html=html if text else None)
    salary = SALARY.search(text)
    if salary:
        job.salary_min, job.salary_max = (float(re.sub(r"\D", "", g)) for g in salary.groups())
        job.salary_currency = "CZK"
        if re.search(r"měsíč|/\s*měsíc", text, re.I):
            job.salary_period = "month"
    if re.search(r"\bHPP\b", text):
        job.employment_type = "HPP"
    place = re.search(r"Místo (?:výkonu práce|práce|pracoviště)\s*:\s*([^<\n·]+)", content.text(separator="\n"), re.I)
    if place is None:
        place = re.search(r"·\s*aktuálně\s+([^·\n]+?)\s*·", text)
    if place:
        job.location_raw = clean(place.group(1)) or None
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx.url)
    box = tree.css_first("#filter__category--preview")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for card in box.css("article"):
        link = card.css_first("a[href]")
        heading = card.css_first("h3")
        if link is None or heading is None:
            raise ParseError("job card without link or title")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        jobs[url] = ParsedJob(external_id=job_id(url), url=url, title=clean(heading.text()))
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
