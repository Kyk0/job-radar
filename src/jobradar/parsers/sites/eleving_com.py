"""Eleving Group career site (Nuxt). The list HTML shows only a few jobs; all are in __NUXT_DATA__."""
import html
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

# a permanent "apply anyway" entry sits among the real jobs
OPEN_APPLICATION = re.compile(r"no matching role|apply here|open application|spontaneous", re.I)


def clean(value) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    script = tree.css_first("script#__NUXT_DATA__")
    if script is None:
        raise ParseError("no page data")
    try:
        data = json.loads(script.text())
        # devalue format: every dict value and list item is an index into the flat array
        key = next(d for d in data if isinstance(d, dict) and "core-cms:job-listings" in d)
        docs = data[data[key["core-cms:job-listings"]]["docs"]]
        jobs = []
        for index in docs:
            doc = {k: data[v] for k, v in data[index].items()}
            title, slug = clean(doc["title"]), doc["slug"]
            if OPEN_APPLICATION.search(title):
                continue
            url = urljoin(ctx.url.split("?")[0].rstrip("/") + "/", slug)
            countries = [clean(data[data[i]["name"]]) for i in doc.get("countries") or []]
            team = doc.get("team")
            jobs.append(ParsedJob(
                external_id=slug, url=url, title=title,
                location_raw=", ".join(countries) or None,
                department=clean(data[team["title"]]) if team else None,
                updated_at=parse_date(doc.get("updatedAt")),
            ))
    except (StopIteration, KeyError, IndexError, TypeError, ValueError) as error:
        raise ParseError(f"job list not found in page data: {error!r}") from error
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])


def fields(tree: LexborHTMLParser) -> dict[str, str]:
    """Label/value pairs of the summary block (mission, salary, team, location)."""
    found = {}
    for label in tree.css("main section span.text-accent.lowercase"):
        value = label.next
        while value is not None and value.tag != "span":
            value = value.next
        if value is not None:
            found[clean(label.text()).lower()] = clean(value.text(separator=" "))
    return found


def description(tree: LexborHTMLParser, mission: str) -> str:
    parts = [f"<p>{html.escape(mission)}</p>"] if mission else []
    for section in tree.css("main section"):
        # the company introduction with the team leader is not part of the advert
        if section.css_first("#job-leader-panel, img, .job-html.lg\\:w-145"):
            continue
        blocks = section.css(".job-html .payload-richtext")
        if not blocks:
            continue
        heading = section.css_first("h2")
        if heading:
            parts.append(f"<h2>{html.escape(clean(heading.text()))}</h2>")
        parts.extend(block.html for block in blocks)
    text = "\n".join(parts)
    text = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", text)
    return re.sub(r"\+\d[\d ()-]{6,}\d", "", text)


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = tree.css_first("main h1")
    if title is None:
        raise ParseError("no job title")
    info = fields(tree)
    slug = ctx.url.split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1]
    job = ParsedJob(
        external_id=slug, url=ctx.url, title=clean(title.text(separator=" ")),
        location_raw=info.get("location") or None,
        department=info.get("team") or None,
        description_html=description(tree, info.get("your mission", "")),
    )
    salary = info.get("salary", "")
    amounts = [float(n.replace(",", "").replace(" ", ""))
               for n in re.findall(r"\d{1,3}(?:[, ]\d{3})+|\d+", salary)]
    currency = re.search(r"EUR|USD|GBP|KES|€", salary)
    if amounts and currency:
        job.salary_min, job.salary_max = amounts[0], amounts[:2][-1]
        job.salary_currency = "EUR" if currency[0] == "€" else currency[0]
        if "month" in salary.lower():
            job.salary_period = "month"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    return detail(tree, ctx) if ctx.page_type == "detail" else listing(tree, ctx)
