import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def _text(node):
    return " ".join(node.text().split()) if node else ""


def _slug(url):
    return urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]


def _listing(tree, ctx):
    groups = tree.css(".career-roles-group")
    if not groups:
        raise ParseError("job list container not found")
    location = None
    for heading in tree.css("h2"):
        match = re.match(r"Open roles in (.+)", _text(heading))
        if match:
            location = match.group(1)
    jobs = {}
    for group in groups:
        department = _text(group.css_first(".career-roles-dept h3")) or None
        for link in group.css("a.career-role[href]"):
            url = urljoin(ctx.url, link.attributes["href"])
            title = _text(link.css_first("h4"))
            if not title:
                raise ParseError("job without a title")
            jobs[url] = ParsedJob(_slug(url), url, title, location_raw=location, department=department)
    if not jobs and any(g.css_first("a[href]") for g in groups):
        raise ParseError("job links not recognised")
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])


def _description(content):
    # Contact e-mails (and the sentence inviting to write to them) are removed
    for link in content.css("a[href*='email-protection'], a[href^='mailto:'], .__cf_email__"):
        link.decompose()
    parts = []
    for node in content.css(".jd-intro, .accordion"):
        if "jd-intro" in (node.attributes.get("class") or ""):
            parts.append(node.html)
            continue
        title = node.css_first(".accordion-title")
        body = node.css_first(".accordion-inner")
        if body:
            if title:
                parts.append(f"<h2>{title.text(strip=True)}</h2>")
            parts.append(body.html)
    html = EMAIL.sub("", "\n".join(parts))
    return re.sub(r"\s*(or )?contact us at(\s|&nbsp;|\xa0)*(?=\.)", "", html)


def _detail(tree, ctx):
    title = _text(tree.css_first("h1.jd-hero-title"))
    content = tree.css_first(".jd-content")
    if not title or content is None:
        raise ParseError("job page structure not found")
    job = ParsedJob(_slug(ctx.url), ctx.url, title, description_html=_description(content))
    if not job.description_html:
        raise ParseError("empty job description")
    others = []
    for meta in tree.css(".jd-card .jd-card-meta"):
        text = _text(meta)
        if "salary" not in text.lower():
            others.append(text)
            continue
        numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
        currency = re.search(r"\b[A-Z]{3}\b", text)
        if numbers:
            lower = text.lower()
            if len(numbers) > 1:
                job.salary_min, job.salary_max = numbers[0], numbers[1]
            elif "up to" in lower:
                job.salary_max = numbers[0]
            else:
                job.salary_min = numbers[0]
            job.salary_currency = currency.group(0) if currency else None
            job.salary_period = "month" if "month" in lower else None
    if len(others) >= 2:
        job.department, job.location_raw = others[0], others[1]
    elif others:
        job.location_raw = others[0]
    return ParseResult([job])


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return _detail(tree, ctx)
    return _listing(tree, ctx)
