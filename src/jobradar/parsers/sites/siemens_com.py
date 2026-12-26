import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w/=.-])(\+\d[\d ()./-]{7,}\d|(\d-)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4})(?![\w/-])")


def job_id(url: str) -> str:
    m = re.search(r"/JobDetail/(?:[^/?#]+/)?(\d+)(?=[/?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    fields: dict[str, LexborNode] = {}
    parts = []
    for field in tree.css("article.article--details div.article__content__view__field"):
        label = field.css_first(".article__content__view__field__label")
        value = field.css_first(".article__content__view__field__value")
        if value is None:
            continue
        if label is not None:
            fields[text(label).lower()] = value
        elif "field--embed-video" not in (field.attributes.get("class") or "") and text(value):
            parts.append(value.html)
    title = tree.css_first('meta[property="og:title"]')
    title_text = " ".join((title.attributes.get("content") or "").split()) if title else ""
    if not title_text or "job id" not in fields:
        raise ParseError("not a job page")
    description = PHONE.sub("", EMAIL.sub("", "".join(parts)))

    places = []
    if "location(s)" in fields:
        box = fields["location(s)"]
        places = [text(li) for li in box.css("li")] or [text(box)]
    mode = text(fields.get("work mode")).lower()
    workplace = None
    if "hybrid" in mode:
        workplace = "hybrid"
    elif "remote" in mode:
        workplace = "remote"
    elif "office" in mode or "site" in mode:
        workplace = "onsite"
    kinds = [text(fields.get(k)) for k in ("job type", "employment type")]

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title_text,
        description_html=description or None,
        location_raw="; ".join(p for p in places if p) or None,
        workplace=workplace,
        department=text(fields.get("field of work")) or None,
        employment_type=", ".join(k for k in kinds if k) or None,
        requisition_id=text(fields.get("job id")) or None,
        published_at=parse_date(text(fields.get("posted since"))),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.section__content__results")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for card in box.css("article.article--result"):
        a = card.css_first("h3 a[href*='/JobDetail/']")
        if a is None:
            raise ParseError("job card without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        location = re.sub(r"\s+,", ",", text(card.css_first(".list-item-location")))
        jobs.append(ParsedJob(
            job_id(url), url, text(a),
            location_raw=location or None,
            department=text(card.css_first(".list-item-family")) or None,
        ))

    pages = []
    for a in tree.css(".list-controls__pagination a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if "folderOffset=" in url and url != ctx.url and url not in pages:
            pages.append(url)
    # the total may be capped ("999+"), then it is not a real count
    total = re.search(r"of\s+([\d,]+)(\+?)\s+results", text(tree.css_first(".list-controls__text__legend")))
    count = int(total.group(1).replace(",", "")) if total and not total.group(2) else None
    complete = ctx.page_type == "listing" and not pages
    next_urls = [(u, "page") for u in pages] + [(j.url, "detail") for j in jobs]
    return ParseResult(jobs, complete=complete, next_urls=next_urls, expected_count=count)
