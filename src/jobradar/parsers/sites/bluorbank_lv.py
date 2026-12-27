"""Parser for BluOr Bank (LV) vacancies."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"^/lv/vakances/([^/]+)/?$")


def job_id(url: str) -> str | None:
    parts = urlsplit(url)
    m = JOB_PATH.match(parts.path)
    host = (parts.hostname or "").removeprefix("www.")
    return m.group(1) if m and host == "bluorbank.lv" else None


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def place(raw: str) -> dict:
    """Split 'Rīgā, birojā / attālināti' into location and workplace."""
    low = raw.lower()
    office = "biroj" in low or "klātien" in low
    remote = "attālin" in low
    workplace = None
    if "hibrīd" in low or (office and remote):
        workplace = "hybrid"
    elif remote:
        workplace = "remote"
    elif office:
        workplace = "onsite"
    cities = [p.strip() for p in raw.split(",")
              if p.strip() and not re.search(r"biroj|klātien|attālin|hibrīd", p, re.I)]
    return {"location_raw": ", ".join(cities) or None, "workplace": workplace}


def salary(offer: str) -> dict:
    number = r"(\d{1,3}(?:[ \xa0]?\d{3})*)"
    m = re.search(rf"(?:no\s+)?{number}\s*(?:līdz|-|–)\s*{number}\s*(?:EUR|eiro|€)", offer)
    low = re.search(rf"\bno\s+{number}\s*(?:EUR|eiro|€)", offer)
    if not (m or low):
        return {}

    def value(s: str) -> float:
        return float(re.sub(r"\s", "", s))

    result = {"salary_min": value((m or low).group(1)), "salary_currency": "EUR"}
    if m:
        result["salary_max"] = value(m.group(2))
    if "mēnesī" in offer:
        result["salary_period"] = "month"
    return result


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    external_id = job_id(ctx.url)
    title = text(tree.css_first(".vacancy-overview h1"))
    content = tree.css_first("section.vacancy-details")
    if not external_id or not title or content is None:
        raise ParseError("not a job page")
    description = content.html
    # The "we offer" cards are written per job and hold the salary.
    offer = tree.css_first("main section.card-grid-block")
    if offer is not None:
        description += offer.html
    job = ParsedJob(external_id, ctx.url, title, description_html=description,
                    **place(text(tree.css_first(".vacancy-overview .employment-type"))),
                    **salary(text(offer)))
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    box = tree.css_first("section.open-vacancies-block")
    if box is None:
        raise ParseError("no vacancy list")
    jobs: dict[str, ParsedJob] = {}
    cards = box.css("li.vacancy-card")
    for card in cards:
        a = card.css_first("a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        external_id = job_id(url)
        title = text(card.css_first(".title"))
        if not external_id or not title:
            continue  # job hosted elsewhere
        raw = ", ".join(text(card.css_first(s)).strip(" ,") for s in (".location", ".type"))
        jobs[external_id] = ParsedJob(external_id, url, title,
                                      department=text(card.css_first(".department")) or None,
                                      **place(raw))
    if not cards and any(job_id(urljoin(ctx.url, a.attributes.get("href") or ""))
                         for a in box.css("a[href]")):
        raise ParseError("job links present but no vacancy cards")
    return ParseResult(list(jobs.values()),
                       next_urls=[(j.url, "detail") for j in jobs.values()])
