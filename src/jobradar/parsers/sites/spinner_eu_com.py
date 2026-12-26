"""Parser for the SPINNER Werkzeugmaschinenfabrik career site."""
import json
import re
from urllib.parse import unquote, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+(?:@|\s*\[at\]\s*)[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+49|\b0)[\d ()/.-]{6,}\d")
CONTACT = re.compile(r"kontakt|ansprechpartner", re.I)
EMPLOYMENT = {"FULL_TIME": "Vollzeit", "PART_TIME": "Teilzeit", "INTERN": "Praktikum",
              "TEMPORARY": "Befristet", "CONTRACTOR": "Freelance"}


def clean(value: str) -> str:
    # U+2060 and friends sit inside "(m/w/d)"
    return " ".join(re.sub("[\u00ad\u200b\u2060\ufeff]", "", value).split())


def text(node) -> str:
    return "" if node is None else clean(node.text(separator=" "))


def job_id(url: str) -> str:
    path = urlsplit(url).path.rstrip("/")
    slug = path.split("/karriere/", 1)[-1] if "/karriere/" in path else path.rsplit("/", 1)[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return unquote(slug)


def first_dict(value) -> dict:
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, dict)), None)
    return value if isinstance(value, dict) else {}


def posting(tree) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        for top in data if isinstance(data, list) else [data]:
            if not isinstance(top, dict):
                continue
            graph = top.get("@graph", [top])
            for item in graph if isinstance(graph, list) else [graph]:
                if isinstance(item, dict) and item.get("@type") == "JobPosting":
                    return item
    return {}


def scrub(markup: str) -> str | None:
    """Remove contact sections and any block naming an email or phone."""
    body = LexborHTMLParser(markup).body
    if body is None:
        return None
    root = body.css_first("div.JobBeschreibung, article.jobSeite") or body
    skipping = False
    for node in list(root.iter(include_text=True)):
        if node.tag in ("h1", "h2", "h3", "h4"):
            skipping = bool(CONTACT.search(text(node)))
        if skipping:
            node.decompose()
    for node in root.css("form, script, style, .weitereJobs"):
        node.decompose()
    # one at a time, innermost last in document order: never touch a removed node
    for node in reversed(root.css("p, li, a")):
        value = text(node)
        if EMAIL.search(value) or PHONE.search(value) or "data-obf-href" in node.attributes:
            node.decompose()
    if not text(root):
        return None
    html = root.inner_html if root.tag == "body" else root.html
    return None if EMAIL.search(html) else html


def detail(tree, ctx: ParseContext) -> ParseResult:
    data = posting(tree)
    heading = text(tree.css_first(".intro-header h1") or tree.css_first("h1"))
    if heading:
        # the subtitle is a paragraph next to the heading in the intro block
        title = " ".join(filter(None, [heading, text(tree.css_first(".intro-header p"))]))
    else:
        meta = tree.css_first('meta[property="og:title"]')
        title = clean(str(data.get("title") or (meta and meta.attributes.get("content")) or ""))
    if not title:
        raise ParseError("no job title")
    box = tree.css_first("div.JobBeschreibung") or tree.css_first("article.jobSeite")
    markup = box.html if box is not None else data.get("description")
    address = first_dict(first_dict(data.get("jobLocation")).get("address"))
    country = address.get("addressCountry")
    if isinstance(country, dict):
        country = country.get("name")
    locality = address.get("addressLocality")
    kinds = data.get("employmentType") or []
    if not isinstance(kinds, list):
        kinds = [kinds]
    posted = data.get("datePosted")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=scrub(markup) if isinstance(markup, str) else None,
        location_raw=locality if isinstance(locality, str) and locality else None,
        country=country if isinstance(country, str) and country else None,
        employment_type=", ".join(EMPLOYMENT.get(str(k), str(k)) for k in kinds) or None,
        published_at=parse_date(posted) if isinstance(posted, str) else None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", "replace"))
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    box = tree.css_first("div.jobListe")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for card in box.css("div.jobangebot"):
        link = card.css_first("a[href]")
        if link is None:
            continue
        url = urljoin(ctx.url, (link.attributes.get("href") or "").strip())
        parts = urlsplit(url)
        if parts.netloc != urlsplit(ctx.url).netloc or not parts.path.startswith("/karriere/"):
            continue
        jobs[url] = ParsedJob(job_id(url), url, text(card.css_first(".jobTitle")),
                              department=text(card.css_first(".jobKategorie")) or None)
    if not jobs and box.css_first("a[href]") is not None:
        raise ParseError("job list has links but no recognised jobs")
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
