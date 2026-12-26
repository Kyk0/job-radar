"""Parser for the Eleving Group (Mogo Finance) career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
PATH = "/work/open-positions/"


def clean(value) -> str:
    return " ".join(str(value or "").split())


def resolve(data, index, depth=0):
    """Decode one value of the Nuxt payload, where containers hold indices into a flat list."""
    if not 0 <= index < len(data) or depth > 8:
        return None
    value = data[index]
    if isinstance(value, dict):
        return {k: resolve(data, v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        if value and isinstance(value[0], str):  # wrapper such as ["Reactive", 5]
            return resolve(data, value[1], depth + 1) if len(value) == 2 and isinstance(value[1], int) else None
        return [resolve(data, v, depth + 1) for v in value]
    return value


def records(value):
    if isinstance(value, dict):
        if value.get("slug") and value.get("title") and ("team" in value or "countries" in value):
            yield value
            return
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from records(item)


def listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    # The HTML shows only the first few jobs ("load more"); the payload has all of them.
    script = tree.css_first("script#__NUXT_DATA__")
    if script is None:
        raise ParseError("no page data")
    data = json.loads(script.text())
    index = next((d["core-cms:job-listings"] for d in data
                  if isinstance(d, dict) and d.get("core-cms:job-listings", -1) >= 0), None)
    if index is None:
        raise ParseError("no job list")
    found = resolve(data, index)
    if not isinstance(found, (dict, list)):
        raise ParseError("bad job list")
    shown = re.search(r"open opportunities\s*\((\d+)\)", tree.body.text(), re.I)
    expected = int(shown.group(1)) if shown else None
    jobs = {}
    for item in records(found):
        slug = item["slug"]
        countries = [clean(c.get("name")) for c in item.get("countries") or [] if isinstance(c, dict)]
        team = item.get("team")
        jobs[slug] = ParsedJob(
            external_id=slug, url=urljoin(ctx.url, PATH + slug), title=clean(item["title"]),
            location_raw=", ".join(filter(None, countries)) or None,
            department=clean(team.get("title")) or None if isinstance(team, dict) else None,
            updated_at=parse_date(item.get("updatedAt") or ""))
    if not jobs and expected != 0 and found not in ([], {"docs": []}):
        raise ParseError("no jobs recognised in the list")
    return ParseResult(list(jobs.values()), next_urls=[(j.url, "detail") for j in jobs.values()],
                       expected_count=expected)


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = tree.css_first("main h1")
    if title is None:
        raise ParseError("no job title")
    facts, parts = {}, []
    for label in tree.css("main section span.text-accent.font-mono"):
        value = label.next
        while value is not None and value.tag != "span":
            value = value.next
        if value is not None:
            facts[clean(label.text()).lower()] = clean(value.text())
    if facts.get("your mission"):
        parts.append(f"<p>{facts['your mission'].replace('&', '&amp;').replace('<', '&lt;')}</p>")
    for section in tree.css("main section"):
        heading = section.css_first("h2")
        texts = [n for n in section.css("div.job-html")
                 if "lg:w-145" not in (n.attributes.get("class") or "")]  # company intro beside the team leader
        if texts and heading is not None:
            parts.append(heading.html)
        parts += [(n.css_first(".payload-richtext") or n).inner_html for n in texts]
    description = "\n".join(parts)
    description = re.sub(r'<a\b[^>]*href="(?:mailto|tel):[^>]*>.*?</a>', "", description, flags=re.S)
    description = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", description)

    job = ParsedJob(
        external_id=urlsplit(ctx.url).path.rstrip("/").rsplit("/", 1)[-1], url=ctx.url,
        title=clean(title.text()), description_html=description or None,
        location_raw=facts.get("location") or None, department=facts.get("team") or None)
    salary = facts.get("salary", "")
    amounts = [float(n.replace(",", "").replace(" ", ""))
               for n in re.findall(r"\d{1,3}(?:[, ]\d{3})+|\d+", salary)]
    currency = re.search(r"\b(EUR|USD|GBP|KES|UGX|TZS|ZMW)\b|€", salary)
    if amounts and currency:
        job.salary_min, job.salary_max = amounts[0], amounts[:2][-1]
        job.salary_currency = currency.group(1) or "EUR"
        period = re.search(r"\b(month|year|hour)", salary, re.I)
        job.salary_period = period.group(1).lower() if period else None
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    return detail(tree, ctx) if ctx.page_type == "detail" else listing(tree, ctx)
