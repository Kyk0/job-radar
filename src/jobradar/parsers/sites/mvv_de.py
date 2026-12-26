import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
REMOTE_HINT = re.compile(r"home.?office", re.I)


def job_id(url: str) -> str:
    m = re.search(r"/jobportal/job/([^/?#]+)/?$", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def options(tree: LexborHTMLParser, selector: str, key: str) -> dict[str, str]:
    found = {(n.attributes.get(key) or ""): text(n) for n in tree.css(selector)}
    found.pop("0", None)  # "Alle"
    return found


def labels(value: str | None, names: dict[str, str]) -> list[str]:
    return [names[i] for i in (value or "").split(",") if i in names]


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.mvv-jobsuche__job-list")
    if box is None:
        raise ParseError("no job list")
    places = options(tree, ".mvv-jobsuche__standort select option", "value")
    categories = options(tree, "div.mvv-jobsuche__jobkategorie li[data-value]", "data-value")
    jobs = {}
    for a in box.css("a.mvv-jobsuche__job[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        where = labels(a.attributes.get("data-standort"), places)
        # home office is offered as a "location" in the filter
        cities = [p for p in where if not REMOTE_HINT.search(p)]
        jobs[url] = ParsedJob(
            job_id(url), url, text(a.css_first(".mvv-jobsuche__label")),
            location_raw=", ".join(cities) or None,
            workplace="hybrid" if len(cities) < len(where) else None,
            department=", ".join(labels(a.attributes.get("data-kategorie"), categories)) or None,
            requisition_id=a.attributes.get("data-kennziffer") or None,
        )
    count = re.search(r"(\d+)\s+offene", text(tree.css_first(".totalJobsText")))
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs],
                       expected_count=int(count.group(1)) if count else None)


def description(page: LexborNode) -> str:
    parts, specific = [], False
    for p in page.css(".mvv-job-detail-new__job-info > p"):
        if p.css_first("i, span.sr-only") is None and text(p):
            parts.append(p.html)
            specific = True
    for block in page.css("div.content-max-width"):
        if block.css_first("h1, .mvv-job-detail-new__benefits-container, .mvv-contact-person"):
            continue
        if block.css_first("h3") is None:
            continue
        classes = (block.parent.attributes.get("class") or "") if block.parent else ""
        if "we-offer" not in classes and not block.css_first(".mvv-job-detail-new__summary"):
            specific = True
        # application paragraphs carry e-mail addresses and phone numbers
        for node in block.css("p, li"):
            if "@" in node.text() or node.css_first("a[href^='mailto:'], a[href^='tel:']"):
                node.decompose()
        parts.append(block.inner_html.strip())
    return "\n".join(parts) if specific else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    page = tree.css_first("div.frame-type-bbjobs_jobdetail") or tree.css_first("main")
    title = text(page.css_first("h1")) if page else ""
    if not title:
        raise ParseError("no job on page")
    info = {}
    for span in page.css(".mvv-job-detail-new__job-info span"):
        label = span.css_first("span.sr-only")
        if label:
            info[text(label).rstrip(":")] = text(span)[len(text(label)):].strip()
    number = re.search(r"Kennziffer:\s*([\w-]+)", text(page.css_first(".mvv-job-detail-new__job-info")))
    where = [p.strip() for p in re.split(r"[,;]", info.get("Standort", "")) if p.strip()]
    cities = [p for p in where if not REMOTE_HINT.search(p)]
    job = ParsedJob(
        job_id(ctx.url), ctx.url, title,
        location_raw=", ".join(cities) or None,
        workplace="hybrid" if len(cities) < len(where) else None,
        employment_type=info.get("Arbeitszeit") or None,
        requisition_id=number.group(1) if number else None,
        description_html=description(page),
    )
    # The JSON-LD datePosted is just the day of the request, so it is not used.
    salary = info.get("Gehalt", "")
    amounts = [float(a.replace(".", "").replace(",", "."))
               for a in re.findall(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?", salary)]
    if amounts and "€" in salary:
        job.salary_min, job.salary_max = min(amounts), max(amounts)
        job.salary_currency = "EUR"
        for word, period in (("Monat", "month"), ("Jahr", "year"), ("Stunde", "hour")):
            if word in salary:
                job.salary_period = period
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
