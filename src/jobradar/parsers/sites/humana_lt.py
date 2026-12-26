import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, number

VERSION = "1"

# The site files its privacy policy under /jobs/, so it shows up in the job list.
NOT_A_JOB = re.compile(r"privatumo-politika|privacy-policy")
CONTACT = r"(?:[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?:\+\s?370|\b8[\s(-]{0,2}6)[\d\s()-]{6,12}\d)"
# "į rankas" (net) averages are deliberately not matched, only gross figures.
GROSS = re.compile(r"(\d(?:[ ]?\d){2,4}(?:[.,]\d+)?)\s*(?:€|Eur)(?:\s*/\s*mėn\.?)?,?\s*(?:bruto|neatskaičius)", re.I)


def clean(value: str) -> str:
    value = re.sub("[\u200b\u200c\u200d\u2060\ufeff]", "", value)
    return " ".join(value.split())


def job_id(url: str) -> str:
    m = re.search(r"/jobs/([^/?#]+)", url)
    if not m or NOT_A_JOB.search(m.group(1)):
        raise ParseError(f"not a job page: {url}")
    return m.group(1)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    external_id = job_id(ctx.url)
    heading = tree.css_first(".page-header h1")
    content = tree.css_first(".entry-content")
    if heading is None or content is None:
        raise ParseError("no job title or text")
    for node in content.css("#jobapp, .wpcf7, form, button, script, style, a[href^='mailto:'], a[href^='tel:']"):
        node.decompose()

    text = clean(content.text(separator=" "))
    amounts = [number(a.replace(" ", "").replace(",", ".")) for a in GROSS.findall(text)]

    location = None
    for h in content.css("h2, h3, h4"):
        if clean(h.text()).lower().startswith("darbo vieta"):
            sibling = h.next
            while sibling is not None and not sibling.tag[0].isalpha():
                sibling = sibling.next
            if sibling is not None and sibling.tag == "p":
                location = clean(sibling.text(separator=" ")).rstrip(".") or None
            break

    # Unwrapping inline tags joins addresses that are split across spans.
    content.unwrap_tags(["span", "a", "strong", "b", "em"])
    description = clean(content.html.replace("&nbsp;", " ").replace("\xa0", " "))
    # Drop the whole text line holding a contact, so that a name next to it goes too.
    description = re.sub(rf"(?<=>)[^<>]*{CONTACT}[^<>]*(?=<)", "", description)

    return ParseResult([ParsedJob(
        external_id=external_id, url=ctx.url, title=clean(heading.text()),
        description_html=description, location_raw=location,
        salary_min=min(amounts) if amounts else None,
        salary_max=max(amounts) if amounts else None,
        salary_currency="EUR" if amounts else None,
        salary_period="month" if amounts else None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.job-listing")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for a in box.css("a.job-listing__item__title[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if NOT_A_JOB.search(url):
            continue
        jobs[url] = ParsedJob(job_id(url), url, clean(a.text()))
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])
