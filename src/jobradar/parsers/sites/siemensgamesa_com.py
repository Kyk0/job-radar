"""Parser for the Omterra career site (Avature portal)."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"\+\d[\d\s().-]{7,}\d")


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str | None:
    """Both forms: FolderDetail?folderId=1 and FolderDetail/Some-Title/1."""
    parts = urlsplit(url)
    if "/FolderDetail" not in parts.path:
        return None
    m = (re.search(r"(?:^|&)folderId=(\d+)", parts.query)
         or re.search(r"/FolderDetail/(?:[^/]+/)?(\d+)/?$", parts.path))
    return m.group(1) if m else None


def parse_list(tree, ctx: ParseContext) -> ParseResult:
    main = tree.css_first("main")
    if main is None:
        raise ParseError("no main content")
    jobs = {}
    # Titles are in headings; other links to a job ("view", share) are only a fallback.
    for selector in ("h2 a[href], h3 a[href], h4 a[href]", "a[href]"):
        for a in main.css(selector):
            url = urljoin(ctx.url, a.attributes.get("href") or "")
            jid = job_id(url)
            title = text(a)
            if not jid or jid in jobs or not title:
                continue
            if re.fullmatch(r"(read|view|see|learn)( more| job| details)?|apply( now)?", title, re.I):
                continue
            job = ParsedJob(jid, url, title)
            card = a.parent
            while card is not None and card.tag != "main":
                cls = card.attributes.get("class") or ""
                if re.search(r"(^|\s)(hot-job-card|article--result)(\s|$)", cls):
                    read_card(card, job)
                    break
                card = card.parent
            jobs[jid] = job

    next_urls, seen = [], set()
    for a in main.css("a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "").split("#")[0]
        path = urlsplit(url).path.rstrip("/")
        # "See all open positions" from the home page, then the pagination of the full list
        if (path.endswith("/jobs/Jobs") or re.search(r"[?&](folderOffset|jobOffset)=\d", url)):
            if urlsplit(url).netloc == urlsplit(ctx.url).netloc and url != ctx.url and url not in seen:
                seen.add(url)
                next_urls.append((url, "page"))

    legend = text(main.css_first(".list-controls__text__legend"))
    if not jobs:
        empty = re.search(r"\b(0 results|no (jobs|results|open positions))\b", text(main), re.I)
        if not empty:
            raise ParseError("no job list found")
    total = re.search(r"\bof\s+([\d,]+)", legend)
    next_urls += [(j.url, "detail") for j in jobs.values()]
    # The home page only shows the "hot jobs"; a paged list is never complete on one page.
    complete = ctx.page_type == "listing" and not seen and main.css_first(".hot-job-card") is None
    return ParseResult(list(jobs.values()), complete=complete, next_urls=next_urls,
                       expected_count=int(total.group(1).replace(",", "")) if total else None)


def read_card(card, job: ParsedJob) -> None:
    job.location_raw = text(card.css_first(".hot-job-card__data, .list-item-location")) or None
    for p in card.css("p.paragraph"):
        label = text(p.css_first("strong"))
        value = text(p).removeprefix(label).strip() or None
        if label.startswith("Business Unit"):
            job.department = value
        elif label.startswith("Working time"):
            job.employment_type = value


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    jid = job_id(ctx.url)
    main = tree.css_first("main .detail")
    if main is None or not jid:
        raise ParseError("not a job page")

    posting = {}
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            posting = data

    fields = {}
    for field in main.css(".article__content__view__field"):
        label = text(field.css_first(".article__content__view__field__label"))
        if label:
            fields[label] = text(field.css_first(".article__content__view__field__value"))

    meta = tree.css_first('meta[property="og:title"]')
    title = " ".join(str(posting.get("title") or (meta.attributes.get("content") if meta else "") or "").split())
    if not title:
        raise ParseError("no job title")

    html = "".join(n.html for n in main.css(".field--rich-text .article__content__view__field__value"))
    html = PHONE.sub("", EMAIL.sub("", re.sub(r'(?i)(mailto|tel):[^"\'>]*', "", html)))

    # The page lists country, state, city; show them city first like the list does.
    places = [text(n) for n in main.css(".posting-location .article__content__view__field__value")]
    mode = fields.get("Remote vs. Office", "").lower()
    workplace = ("hybrid" if "hybrid" in mode else "onsite" if "only" in mode
                 else "remote" if "remote" in mode else None)

    return ParseResult([ParsedJob(
        external_id=jid, url=ctx.url, title=title,
        description_html=html or None,
        location_raw=", ".join(p for p in reversed(places) if p) or None,
        workplace=workplace,
        department=fields.get("Business Unit") or None,
        employment_type=fields.get("Full / Part time") or None,
        requisition_id=fields.get("Job ID") or None,
        published_at=parse_date(posting.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
