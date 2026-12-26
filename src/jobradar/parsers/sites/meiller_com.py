"""Parser for jobs.meiller.com (Recruitee career site)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# Paragraphs naming a contact person or giving contact data; a bare "Ansprechpartner" is normal job text.
CONTACT = re.compile(
    r"Ansprechpartner\S*\s+(für\s+(deine|Ihre|die)\s+Bewerbung|ist\b)"
    r"|(deine?|Ihre?)\s+Ansprechpartner\S*\s*(:|ist\b)"
    r"|Bei\s+(Rück)?[Ff]ragen|[\w.+-]+@[\w-]+\.\w+|Telefon(nummer)?\b|\+49[\d\s()/-]{6,}",
)
WORKPLACES = {"hybrid": "hybrid", "vor ort": "onsite", "homeoffice": "remote"}
PERIODS = {"Jahr": "year", "Monat": "month", "Stunde": "hour"}


def job_id(url: str) -> str:
    m = re.fullmatch(r"/o/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def locations(node: LexborNode) -> str | None:
    found = [text(li) for li in node.css("li.custom-css-style-job-location")]
    return "; ".join(dict.fromkeys(f for f in found if f)) or None


def salary(job: ParsedJob, value: str) -> None:
    amounts = [float(a.replace(".", "").replace(",", "."))
               for a in re.findall(r"\d+(?:\.\d{3})*(?:,\d+)?", value)]
    if not amounts:
        return
    if len(amounts) > 1:
        job.salary_min, job.salary_max = amounts[0], amounts[1]
    elif re.match(r"\s*(ab|von|min)", value, re.I):
        job.salary_min = amounts[0]
    elif re.match(r"\s*(bis|max)", value, re.I):
        job.salary_max = amounts[0]
    else:
        job.salary_min = job.salary_max = amounts[0]
    job.salary_currency = "EUR"
    job.salary_period = next((v for k, v in PERIODS.items() if k in value), None)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("h1"))
    headings = tree.css("h2.custom-css-style-job-description, h2.custom-css-style-job-requirements")
    if not title or not headings:
        raise ParseError("no job title or job text")
    parts = []
    for h2 in headings:
        section = h2.parent
        for node in section.css("p, li"):
            if CONTACT.search(text(node)):
                node.decompose()
        parts.append(section.html)
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html="".join(parts))
    head = tree.css_first("h1").parent
    job.location_raw = locations(head)
    job.department = text(head.css_first("li[data-cy='department-name']")) or None
    for li in head.css("ul > li"):
        value = text(li)
        if value.lower() in WORKPLACES:
            job.workplace = WORKPLACES[value.lower()]
        elif "€" in value:
            salary(job, value)
    for span in tree.css("h2 ~ div > span"):
        value = text(span)
        if re.match(r"(Vollzeit|Teilzeit|Ausbildung|Praktikum|Werkstudent|Minijob|Befristet|Unbefristet)", value, re.I):
            job.employment_type = value
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("[data-testid='offer-list-grid']")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for a in box.css("a[href*='/o/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        key = job_id(url)
        if key in jobs:  # the second link of a row is the "Job ansehen" button
            continue
        job = jobs[key] = ParsedJob(key, url, text(a))
        row = a.parent
        while row is not None and row.tag != "tr":
            row = row.parent
        if row is not None:
            job.location_raw = locations(row)
            cells = row.css("td")
            if len(cells) >= 4:
                job.department = text(cells[2]) or None
    counter = re.match(r"\d+", text(box.css_first("[data-testid='jobs-counter']")))
    expected = int(counter.group()) if counter else None
    if not jobs and expected:
        raise ParseError("jobs are counted but no job links found")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found], expected_count=expected)
