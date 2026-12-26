"""Parser for the Diamo career site (kariera.diamo.cz)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

MONTHS = ("ledna", "února", "března", "dubna", "května", "června",
          "července", "srpna", "září", "října", "listopadu", "prosince")


def job_id(url: str) -> str:
    m = re.fullmatch(r"/volne-pozice/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def czech_date(value: str):
    m = re.search(r"(\d{1,2})\.\s*(\w+)\s+(\d{4})", value)
    if not m or m.group(2).lower() not in MONTHS:
        return None
    month = MONTHS.index(m.group(2).lower()) + 1
    return parse_date(f"{m.group(3)}-{month:02d}-{int(m.group(1)):02d}")


def scrub(html: str) -> str:
    """Drop e-mail addresses and phone numbers of contact persons."""
    html = re.sub(r"<a\b[^>]*href=[\"'](?:mailto|tel):[^>]*>.*?</a>", "", html, flags=re.S | re.I)
    html = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", html)
    return re.sub(r"(?:\+420[\s\xa0]*)?(?<!\d)\d{3}(?:[\s\xa0]|&nbsp;)*\d{3}(?:[\s\xa0]|&nbsp;)*\d{3}(?!\d)", "", html)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    main = tree.css_first("main")
    title = text(main.css_first("h1")) if main else ""
    parts = main.css("div.text-xl, div.dw_typo") if main else []
    if not title or not parts:
        raise ParseError("no job title or text")

    location = None
    for label in main.css("div.text-sm"):
        if text(label).startswith("Místo výkonu"):
            location = text(label.parent.css_first("h2")) or None

    published = None
    for p in main.css("p"):
        if text(p).startswith("Zveřejněno"):
            published = czech_date(text(p))
            break

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, location_raw=location,
        published_at=published, description_html=scrub("\n".join(p.html for p in parts)),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    # the filter select stays on the page even with no open jobs
    box = tree.css_first('[x-ref="list"]')
    if box is None:
        raise ParseError("no vacancy list")
    domains = {o.attributes.get("value"): text(o) for o in tree.css("select#f_domain option")
               if o.attributes.get("value")}

    jobs = []
    for card in box.css("[data-job]"):
        a = card.css_first("h2 a[href]")
        if a is None:
            raise ParseError("job card without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        location = published = None
        for p in card.css("p"):
            value = text(p.css_first("strong"))
            if text(p).startswith("Místo výkonu"):
                location = value or None
            elif text(p).startswith("Zveřejněno"):
                published = czech_date(value)
        jobs.append(ParsedJob(
            external_id=job_id(url), url=url, title=text(a), location_raw=location,
            published_at=published, department=domains.get(card.attributes.get("data-domain")),
        ))
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
