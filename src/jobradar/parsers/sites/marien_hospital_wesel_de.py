"""Parser for jobs.prohomine.de (Recruitee career site)."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# Blocks that name a contact person, phone or mail address.
CONTACT = re.compile(
    r"@|\b(Herrn?|Frau)\s+(?!/)(Dr\.\s*|Prof\.\s*)*[A-ZÄÖÜ]|Telefon|\bTel\.|\bFon\b|"
    r"(?<!\d)0\d{2,5}\s*[/\-–]?\s*\d{2,}[\s\-–]*\d+"
)


def job_id(url: str) -> str:
    m = re.search(r"/o/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def app_data(tree: LexborHTMLParser) -> dict:
    """The page embeds all offers as JSON; the visible cards are only a selection."""
    for node in tree.css("[data-props]"):
        try:
            data = json.loads(node.attributes.get("data-props") or "")
        except ValueError:
            continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if isinstance(item.get("offers"), list):
                    return item
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    raise ParseError("no offer data")


def translated(item: dict, key: str) -> str | None:
    langs = item.get("translations") or {}
    lang = langs.get(item.get("primaryLangCode")) or langs.get("de") or next(iter(langs.values()), {})
    return " ".join((lang.get(key) or "").split()) or None


def parse_list(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    data = app_data(tree)
    departments = {d.get("id"): translated(d, "name") for d in data.get("departments") or []}
    jobs = []
    for offer in data["offers"]:
        if offer.get("status", "published") != "published":
            continue
        slug = offer.get("slug")
        title = translated(offer, "title")
        if not slug or not title:
            raise ParseError("offer without slug or title")
        url = urljoin(ctx.url, f"/o/{slug}")
        published = offer.get("publishedAt")
        jobs.append(ParsedJob(
            external_id=slug, url=url, title=title,
            location_raw=offer.get("city") or None,
            department=departments.get(offer.get("departmentId")),
            employment_type=offer.get("employmentType") or offer.get("employmentTypeCode"),
            published_at=parse_date(published) if published else None,
        ))
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])


def clean(description: str) -> str:
    # drop the "Kontakt" section up to the next heading
    description = re.sub(
        r"<h[1-6][^>]*>(?:\s|<[^h/][^>]*>)*(?:Ihr(?:e)? )?(?:Kontakt|Ansprechpartner)"
        r".*?(?=<h[1-6]|$)", "", description, flags=re.S | re.I)
    body = LexborHTMLParser(description).body
    for node in body.css("img, figure"):
        node.decompose()
    for node in reversed(body.css("p, li")):
        if CONTACT.search(node.text()):
            node.decompose()
    return body.inner_html.strip()


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    for script in tree.css("script[type='application/ld+json']"):
        data = json.loads(script.text())
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            break
    else:
        raise ParseError("no JobPosting")
    places = data.get("jobLocation") or []
    if isinstance(places, dict):
        places = [places]
    cities = [(p.get("address") or {}).get("addressLocality") for p in places]
    department = tree.css_first("li[data-cy='department-name']")
    posted = data.get("datePosted")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url,
        title=" ".join((data.get("title") or "").split()),
        description_html=clean(data.get("description") or ""),
        location_raw=", ".join(dict.fromkeys(c for c in cities if c)) or None,
        department=" ".join(department.text().split()) if department else None,
        employment_type=data.get("employmentType"),
        published_at=parse_date(posted) if posted else None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
