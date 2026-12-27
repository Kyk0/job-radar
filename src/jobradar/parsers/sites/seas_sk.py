"""Parser for the Slovenské elektrárne career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, number, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"/pracovna-ponuka/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    if node is None:
        return ""
    # titles carry invisible word joiners inside "(m/ž)"
    return " ".join(node.text().replace("\u2060", "").split())


def salary(value: str) -> dict:
    # e.g. "od 1 900 EUR / mesiac (brutto)*"; "dohodou" has no amount
    amount = r"(\d{1,3}(?:[ .]\d{3})+|\d+)(?:,(\d{1,2}))?"
    m = re.search(rf"{amount}(?:\s*(?:-|–|až|do)\s*{amount})?\s*(?:€|EUR)", value)
    if not m:
        return {}
    low, high = [
        number(re.sub(r"[ .]", "", whole) + "." + (cents or "0")) if whole else None
        for whole, cents in (m.group(1, 2), m.group(3, 4))
    ]
    before = value[:m.start()].lower()
    if high is None:
        if re.search(r"\bdo\b", before):
            low, high = None, low
        elif not re.search(r"\bod\b", before):
            high = low
    period = "month" if "mesia" in value.lower() else "hour" if "hod" in value[m.end():].lower() else None
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR", "salary_period": period}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.se-pp")
    title = text(article.css_first("h1.se-pp__title")) if article else ""
    if not title:
        raise ParseError("no job article")
    parts = []
    # benefits accordion is company-wide text, so it is left out
    for selector in (".se-pp__intro", ".se-pp__content", "#se-pp-who-we-seek", ".se-pp__salary-note"):
        node = article.css_first(selector)
        if node is None:
            continue
        for empty in node.css("h3.se-pp__h3"):
            following = empty.next
            while following is not None and following.tag == "-text":
                following = following.next
            if following is not None and not text(following):
                empty.decompose()
        if text(node):
            parts.append(node.html)
    labels = [text(n) for n in article.css(".se-pp__label")]
    published = None
    for script in tree.css('script[type="application/ld+json"]'):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            published = parse_date(m.group(1))
            break
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="\n".join(parts) or None,
        location_raw=text(article.css_first('[itemprop="jobLocation"]')) or None,
        employment_type=next((x for x in labels if "úväzok" in x.lower() or "dohod" in x.lower()), None),
        published_at=published,
        **salary(text(article.css_first('[itemprop="baseSalary"]'))),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#sePpResults")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for card in box.css("article.se-pp-card"):
        a = card.css_first(".se-pp-card__title a[href]")
        if a is None:
            raise ParseError("job card without title link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        jobs[url] = ParsedJob(
            job_id(url), url, text(a),
            location_raw=text(card.css_first(".se-pp-card__meta-item--location")) or None,
            employment_type=text(card.css_first(".se-pp-card__subtitle")) or None,
        )
    # the menu badge holds the total; further pages load by AJAX POST only, so they have no URL
    count = text(tree.css_first('a[href*="/volne-pozicie"] + span.menu-count'))
    expected = int(count) if count.isdigit() else None
    paged = any(b.attributes.get("data-page") != "1" for b in tree.css("#sePpPagination [data-page]"))
    complete = not paged and (expected is None or len(jobs) >= expected)
    return ParseResult(list(jobs.values()), complete=complete, expected_count=expected,
                       next_urls=[(u, "detail") for u in jobs])
