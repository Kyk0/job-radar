"""Omterra career site (Avature portal)."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

JOB_LINK = "h3 a[href*='/FolderDetail']"


def job_id(url: str) -> str:
    m = re.search(r"[?&]folderId=(\d+)|/FolderDetail/(?:[^/?#]+/)?(\d+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1) or m.group(2)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_list(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    # The landing page holds only the hot jobs; the other list pages were not available as samples.
    selector = ".section__hot-jobs"
    if ctx.page_type == "page":
        selector += ", .results, .section--results"
    boxes = tree.css(selector)
    if ctx.page_type == "page" and not boxes:
        boxes = tree.css("article.article--result")
    if not boxes:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for box in boxes:
        cards = box.css(".hot-job-card, article.article--result") or [box]
        for card in cards:
            for a in card.css(JOB_LINK):
                url = urljoin(ctx.url, a.attributes.get("href") or "")
                fields = {}
                for p in card.css(".hot-job-card__body p") if card is not box else []:
                    label = text(p.css_first("strong"))
                    fields[label.rstrip(":")] = text(p)[len(label):].strip()
                jobs.setdefault(job_id(url), ParsedJob(
                    job_id(url), url, text(a),
                    location_raw=text(card.css_first(".hot-job-card__data")) or None,
                    department=fields.get("Business Unit") or None,
                    employment_type=fields.get("Working time") or None))
    # "View more", "See all open positions" and result paging
    more = tree.css(".section__hot-jobs a[href$='/HotJobs'], a.button[href$='/jobs/Jobs'], "
                    "a[href*='jobOffset=']")
    pages = dict.fromkeys(urljoin(ctx.url, a.attributes.get("href") or "") for a in more)
    next_urls = [(u, "page") for u in pages if u != ctx.url]
    next_urls += [(j.url, "detail") for j in jobs.values()]
    return ParseResult(list(jobs.values()), complete=False, next_urls=next_urls)


def posted(tree: LexborHTMLParser):
    for script in tree.css("script[type='application/ld+json']"):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("datePosted"):
            return parse_date(data["datePosted"])
    return None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    panel = tree.css_first("div.detail")
    if panel is None:
        raise ParseError("no job panel")
    title = text(panel.css_first("h3.section__header__text__title"))
    if not title:
        raise ParseError("no job title")
    fields = {}
    for f in panel.css(".article__content__view__field"):
        label = text(f.css_first(".article__content__view__field__label"))
        if label:
            fields[label] = text(f.css_first(".article__content__view__field__value"))
    # fields come as country, state, city
    places = [text(n) for n in panel.css(".posting-location")]
    step = 3 if len(places) % 3 == 0 else len(places) or 1
    location = "; ".join(
        ", ".join(p for p in reversed(places[i:i + step]) if p) for i in range(0, len(places), step))
    remote = fields.get("Remote vs. Office", "").lower()
    workplace = None
    if "hybrid" in remote:
        workplace = "hybrid"
    elif remote.startswith("remote"):
        workplace = "remote"
    elif remote.startswith("office"):
        workplace = "onsite"
    body = "".join(n.html or "" for n in panel.css(".field--rich-text .article__content__view__field__value"))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=body or None, location_raw=location or None, workplace=workplace,
        department=fields.get("Business Unit") or None,
        employment_type=fields.get("Full / Part time") or None,
        requisition_id=fields.get("Job ID") or None,
        published_at=posted(tree),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
