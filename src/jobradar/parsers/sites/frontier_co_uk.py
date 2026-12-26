"""Parser for the Frontier Developments career site (Nuxt, Lever-backed)."""
import html
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, number, parse_date

VERSION = "1"
JOB_PATH = re.compile(r"^/careers/[^/]+/[^/]+/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/?$")


def text(node):
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url):
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def resolve(data, i, depth=0):
    """Nuxt payload: a flat array where containers hold indices into it."""
    if depth > 12 or not isinstance(i, int) or not 0 <= i < len(data):
        return None
    v = data[i]
    if isinstance(v, dict):
        return {k: resolve(data, x, depth + 1) for k, x in v.items()}
    if isinstance(v, list):
        if v and isinstance(v[0], str):  # wrapper such as ["Reactive", 5]
            return resolve(data, v[1], depth + 1) if len(v) == 2 else None
        return [resolve(data, x, depth + 1) for x in v]
    return v


def find_posting(tree, jid):
    script = tree.css_first("script#__NUXT_DATA__")
    if script is None:
        raise ParseError("no page data")
    data = json.loads(script.text())
    for v in data:
        if isinstance(v, dict) and f"job-posting-{jid}" in v:
            queue = [resolve(data, v[f"job-posting-{jid}"])]
            for node in queue:  # breadth first; the queue grows while we walk it
                if isinstance(node, dict):
                    if isinstance(node.get("content"), dict) and "categories" in node:
                        return node
                    queue.extend(node.values())
                elif isinstance(node, list):
                    queue.extend(node)
    raise ParseError("no job posting in page data")


def description(content):
    parts = [content.get("descriptionHtml") or ""]
    for item in content.get("lists") or []:
        if item and item.get("content"):
            parts.append(f"<h4>{html.escape(item.get('text') or '')}</h4><ul>{item['content']}</ul>")
    parts.append(content.get("closingHtml") or "")
    return "".join(parts).strip() or None


def parse_detail(tree, ctx):
    jid = job_id(ctx.url)
    posting = find_posting(tree, jid)
    cats = posting.get("categories") or {}
    title = text(tree.css_first("article.v-careers-job h1")) or (posting.get("text") or "").strip()
    if not title:
        raise ParseError("no job title")
    published = None
    for script in tree.css('script[type="application/ld+json"]'):
        for node in json.loads(script.text()).get("@graph", []):
            if node.get("@type") == "JobPosting":
                published = parse_date(node.get("datePosted"))
    salary = posting.get("salaryRange") or {}
    country = posting.get("country")
    return ParsedJob(
        external_id=jid, url=ctx.url, title=title,
        description_html=description(posting["content"]),
        location_raw=cats.get("location"), employment_type=cats.get("commitment"),
        department=text(tree.css_first(".c-generic-masthead__info-headings > a")) or None,
        country=country if isinstance(country, str) else None,
        salary_min=number(salary.get("min")), salary_max=number(salary.get("max")),
        salary_currency=salary.get("currency"), salary_period=salary.get("interval"),
        published_at=published,
    )


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return ParseResult([parse_detail(tree, ctx)], complete=False)
    box = tree.css_first(".c-careers-job-listing__departments")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for section in box.css("section.c-careers-job-listing__department"):
        department = text(section.css_first("h3 a")) or None
        for li in section.css("li"):
            a = li.css_first(".c-careers-job-listing__department-list-cta a[href]")
            if a is None:
                continue
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
                continue
            fields = {text(d.css_first("dt")): text(d.css_first("dd")) for d in li.css("dl > div")}
            jid = job_id(url)
            jobs[jid] = ParsedJob(
                jid, url, text(li.css_first("h4")), department=department,
                location_raw=fields.get("Location") or None,
                employment_type=fields.get("Term") or None,
            )
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
