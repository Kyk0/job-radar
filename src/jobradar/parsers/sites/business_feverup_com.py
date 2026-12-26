"""Parser for the Fever careers site (careers.feverup.com)."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_URL = re.compile(r"/jobs/(\d+)(?:/|$)")
EMAIL = re.compile(r"(?:mailto:)?[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
ACCENTS = str.maketrans("àáâãäåąçćčèéêëęěìíîïıłñńňòóôõöøřśšşțţùúûüůýÿžźżğ",
                        "aaaaaaaccceeeeeeiiiiilnnnoooooorsssttuuuuuyyzzzg")


def clean(value) -> str:
    return " ".join(str(value or "").split())


def slugify(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower().translate(ACCENTS)).strip("-")


def unwrap(value):
    """Decode Astro's island props: [0, plain or object], [1, array, possibly as JSON text]."""
    kind, data = value
    if kind == 1:
        return [unwrap(v) for v in (json.loads(data) if isinstance(data, str) else data)]
    if isinstance(data, dict):
        return {k: unwrap(v) for k, v in data.items()}
    return data


def island_jobs(tree: LexborHTMLParser) -> list:
    for node in tree.css("astro-island[props]"):
        if "/Jobs." not in (node.attributes.get("component-url") or ""):
            continue
        try:
            return unwrap(json.loads(node.attributes.get("props") or "")["jobs"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ParseError(f"unreadable job data: {exc}") from exc
    raise ParseError("no job list")


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    # only the first cards are rendered as links; the data holds all jobs but no URLs
    links = {}
    for a in tree.css("a[href*='/jobs/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        m = JOB_URL.search(url)
        if m:
            links[m.group(1)] = url
    jobs = {}
    for item in island_jobs(tree):
        job_id, title = clean(item.get("id")), clean(item.get("title"))
        if not job_id.isdigit() or not title:
            raise ParseError("job without id or title")
        url = links.get(job_id) or urljoin(ctx.url, f"/jobs/{job_id}/{slugify(title)}/")
        # "country" is not used: the site's values contradict the city (e.g. Sydney, Spain)
        jobs[job_id] = ParsedJob(
            job_id, url, title,
            location_raw=clean(item.get("location")) or None,
            department=clean(item.get("department")) or None,
            employment_type=clean(item.get("employmentType")) or None,
            published_at=parse_date(item.get("createdAt")),
        )
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found], company_name="Fever")


def posting(tree: LexborHTMLParser) -> dict:
    for node in tree.css("script[type='application/ld+json']"):
        try:
            data = json.loads(node.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    raise ParseError("no JobPosting data")


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type != "detail":
        return parse_listing(tree, ctx)
    match = JOB_URL.search(ctx.url)
    data = posting(tree)
    content = tree.css_first("div.custom-job-detail")
    title = clean(data.get("title"))
    if not match or content is None or not title:
        raise ParseError("not a job page")
    place = data.get("jobLocation") or {}
    address = (place.get("address") or {}) if isinstance(place, dict) else {}
    return ParseResult([ParsedJob(
        match.group(1), ctx.url, title,
        description_html=EMAIL.sub("", content.html or ""),
        location_raw=clean(address.get("addressLocality")) or None,
        employment_type=clean(data.get("employmentType")) or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False, company_name="Fever")
