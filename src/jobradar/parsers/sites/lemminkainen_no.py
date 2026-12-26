"""Parser for the Peab Asfalt (Lemminkäinen Norge) job list."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

JOB_PATH = re.compile(r"/ledige-stillinger-no/(\d{4}/[^/]+/[^/]+)/?$")
EMAIL_PHONE = re.compile(r"[\w.+-]+\s?@\s?[\w-]+\.\w+|(?<![\d.])(?:\+47\s?)?(?:\d\s?){7}\d(?![\d.])")
CONTACT = re.compile(r"spørsmål[^.?]*(kontakt|:)|ta( gjerne)? kontakt|kontaktperson|^kontakt\b", re.I)
NAME = re.compile(r"^([A-ZÆØÅ][\w-]*\.?\s){1,3}[A-ZÆØÅ][\w-]+(\s?,.*)?$")


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def strip_contacts(box) -> None:
    doomed = []
    after_intro = False
    for node in box.css("p, li, h2, h3, h4"):
        line = " ".join(node.text().split())
        if CONTACT.search(line):
            doomed.append(node)
            after_intro = True
        elif EMAIL_PHONE.search(line):
            doomed.append(node)
        elif after_intro:
            # names, titles and "Mob:" labels following the contact introduction
            if len(line) < 60 and (not line or NAME.match(line) or line.endswith(":")
                                   or not line.endswith((".", "!", "?"))):
                doomed.append(node)
            else:
                after_intro = False
    for node in reversed(doomed):
        node.decompose()


def posting(tree) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    return {}


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    head = tree.css_first("main div.adwayjobpage")
    title = text(head.css_first("h1")) if head else ""
    if not title:
        raise ParseError("no job page")
    data = posting(tree)
    places = data.get("jobLocation") or []
    places = [places] if isinstance(places, dict) else places
    names = [(p.get("address") or {}).get("addressLocality") for p in places]
    location = ", ".join(dict.fromkeys(n for n in names if n))
    if not location:
        location = re.sub(r"^Søkes til\s+", "", text(head.css_first("p.preamble")))
    body = head.parent
    for node in body.css("div.adwayjobpage > h1, div.adwayjobpage > p.preamble, div.cta, "
                         "script, style, form, img"):
        node.decompose()
    for node in body.css("p"):
        if text(node).startswith("Søknadsfrist"):
            node.decompose()
    strip_contacts(body)
    description = body.inner_html.strip() if text(body) else ""
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description, location_raw=location or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("ul.filter-list__list")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for a in box.css("li a.filter-list__link[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        if parts.netloc != urlsplit(ctx.url).netloc or not JOB_PATH.search(parts.path):
            continue
        cell = {kind: text(a.css_first(f".filter-list__cell--{kind}"))
                for kind in ("title", "company", "location", "date")}
        # The same job is listed once per location.
        job = jobs.get(url)
        if job is None:
            jobs[url] = ParsedJob(
                external_id=job_id(url), url=url, title=cell["title"],
                location_raw=cell["location"] or None, department=cell["company"] or None,
                published_at=parse_date(cell["date"]))
        elif cell["location"] and cell["location"] not in (job.location_raw or "").split(", "):
            job.location_raw = ", ".join(filter(None, [job.location_raw, cell["location"]]))
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])
