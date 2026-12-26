"""Parser for the PKB Private Bank career site."""
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/job/view-job\.php\?(?:[^#]*&)?id=(\d+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def date(node: LexborNode | None):
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text(node))  # day first
    return parse_date(f"{m[3]}-{int(m[2]):02}-{int(m[1]):02}") if m else None


def page_url(url: str, page: int) -> str:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    query["page"] = str(page)
    return urlunsplit(parts._replace(query=urlencode(query)))


def row(box: LexborNode, icon: str) -> LexborNode | None:
    for tr in box.css("tr"):
        if tr.css_first(f"th span.{icon}"):
            return tr.css_first("td")
    return None


def clean(html: str) -> str:
    # drop any contact e-mail or phone number from the job text
    html = re.sub(r"<a\b[^>]*href=[\"'](?:mailto|tel):[^>]*>.*?</a>", "", html, flags=re.S | re.I)
    html = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", html)
    return re.sub(r"(?:\+|\b00)\d[\d ()./-]{7,}\d", "", html)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    body = tree.css_first("div[itemprop='description']")
    heading = tree.css_first("h1[itemprop='title']")
    if body is None or heading is None:
        raise ParseError("no job text or title")
    # the h1 also holds the employer name and a share link
    title = " ".join(heading.text(deep=False, separator=" ").split())
    if not title:
        raise ParseError("empty title")
    description = body.html
    skills = tree.css_first("span[itemprop='skills']")
    if skills is not None and text(skills):
        description += "<h3>Competenze richieste</h3>" + skills.html
    place = [text(tree.css_first(f"[itemprop='{p}']"))
             for p in ("addressLocality", "addressRegion", "addressCountry")]
    types = [text(n) for n in tree.css("[itemprop='employmentType']")]
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=clean(description),
        location_raw=", ".join(p for p in place if p) or None,
        department=text(tree.css_first("[itemprop='occupationalCategory']")) or None,
        employment_type=", ".join(dict.fromkeys(t for t in types if t)) or None,
        published_at=date(tree.css_first("[itemprop='datePosted']")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#searchResults")
    if box is None:
        raise ParseError("no result list")
    jobs = []
    for item in box.css("div.singleResult"):
        heading = item.css_first("a[href*='view-job.php'] h3")
        if heading is None:
            continue
        url = urljoin(ctx.url, heading.parent.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        place = ""
        city = item.css_first(".citySpan")
        if city is not None:
            place = text(city.parent)
            place = re.sub(r"\s+,", ",", place)
        jobs.append(ParsedJob(
            job_id(url), url, text(heading),
            location_raw=place or None,
            department=text(row(item, "nameplate")) or None,
            published_at=date(item.css_first("span.date")),
        ))
    count = text(tree.css_first("#totalResultsCount"))
    total = int(count) if count.isdigit() else None
    if not jobs and total != 0:
        raise ParseError("no jobs found, but the page does not say there are none")

    next_urls = [(j.url, "detail") for j in jobs]
    pages = set()
    for a in tree.css("#pageButtonsContainer a[href*='page=']"):
        m = re.search(r"[?&]page=(\d+)", a.attributes.get("href") or "")
        if m:
            pages.add(int(m[1]))
    # the buttons may be script-driven, so also derive the pages from the total
    if ctx.page_type == "listing" and total and jobs and total > len(jobs):
        pages.update(range(2, -(-total // len(jobs)) + 1))
    next_urls += [(page_url(ctx.url, p), "page") for p in sorted(pages) if p > 1]
    complete = ctx.page_type == "listing" and not pages - {1} and (total is None or len(jobs) >= total)
    return ParseResult(jobs, complete=complete, next_urls=next_urls, expected_count=total)
