import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"/karriere/ausbildung/detail/([^/]+)/?$")


def _clean(text):
    return " ".join(text.split())


def _split_title(raw):
    # The location, if any, follows the "(m/w/d)" marker or a final "in <City>".
    raw = _clean(raw)
    m = (re.match(r"(.*\([mwfdx/ ]+\))\s+(?:in\s+)?([A-ZÄÖÜ].+)$", raw)
         or re.match(r"(.+?)\s+in\s+([A-ZÄÖÜ][\wäöüß-]+)$", raw))
    return (m.group(1), m.group(2)) if m else (raw, None)


def _job(job_id, url, raw_title):
    title, location = _split_title(raw_title)
    kind = next((k for k in ("Ausbildung", "Duales Studium", "Praktikum")
                 if title.startswith(k)), None)
    return ParsedJob(external_id=job_id, url=url, title=title,
                     location_raw=location, employment_type=kind)


def _listing(tree, ctx):
    box = tree.css_first('[data-ce="rzvacancies_traininglist"]')
    if box is None:
        raise ParseError("job list container not found")
    host = urlsplit(ctx.url).netloc
    jobs = {}
    for a in box.css("a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        m = JOB_PATH.search(parts.path)
        title = _clean(a.text(separator=" "))
        # Each job is linked twice: the title link comes first, then the "more" button.
        if m and parts.netloc == host and title and m.group(1) not in jobs:
            jobs[m.group(1)] = _job(m.group(1), url, title)

    # The heading names the site for all jobs, also those without a city in the title.
    heading = box.css_first("h1, h2")
    city = _split_title(heading.text())[1] if heading else None
    for job in jobs.values():
        job.location_raw = job.location_raw or city
    found = list(jobs.values())
    return ParseResult(jobs=found, next_urls=[(j.url, "detail") for j in found],
                       company_name="GEDIA")


def _detail(tree, ctx):
    box = tree.css_first('[data-ce="rzvacancies_trainingdetail"]')
    heading = box.css_first("h1") if box else None
    m = JOB_PATH.search(urlsplit(ctx.url).path)
    if heading is None or m is None:
        raise ParseError("job detail not found")
    job = _job(m.group(1), ctx.url, heading.text())
    if job.location_raw is None:
        page_title = tree.css_first("title")
        head = page_title.text().split("|")[0] if page_title else ""
        job.location_raw = _split_title(head)[1]

    # Intro, task headings and lists, then the fact cards; status and apply blocks are left out.
    parts = []
    for node in box.css("h2, .rte, .swiper-slide .text-headlineSmall"):
        classes = node.attributes.get("class") or ""
        if node.tag == "h2":
            following = node.next
            while following is not None and following.tag == "-text":
                following = following.next
            if following is None or "rte" not in (following.attributes.get("class") or ""):
                continue
            parts.append(f"<h2>{node.inner_html}</h2>")
        elif "rte" in classes.split():
            parts.append(f"<div>{node.inner_html}</div>")
        else:
            parts.append(f"<p>{node.inner_html}</p>")
    html = "".join(parts)
    # Drop e-mail links and addresses that an advert text may contain.
    html = re.sub(r'<a\b[^>]*href="(?:mailto|tel):[^>]*>.*?</a>', "", html, flags=re.S)
    job.description_html = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "", html) or None
    return ParseResult(jobs=[job], company_name="GEDIA")


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", errors="replace"))
    if ctx.page_type == "detail":
        return _detail(tree, ctx)
    return _listing(tree, ctx)
