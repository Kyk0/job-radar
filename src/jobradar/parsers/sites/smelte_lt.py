"""Parser for Klaipėdos Smeltė (smelte.lt)."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

CONTACT_HEADING = re.compile(r"<(p|h[1-6])\b[^>]*>(?:\s|&nbsp;|<[^>]+>)*(?:Kontaktin|Contact)", re.I)
# e-mail, or a phone number: "+370...", "8 6xx xxxxx", "(8 46) 496209"
PRIVATE = re.compile(r"[\w.+-]+@[\w-]+\.\w+|(?:\+370|\(\s*8[\s\xa0]*\d{1,3}\s*\)|\b8[\s\xa0-]?[3-6]\d{1,2})(?:[\s\xa0-]?\d){5,7}")
AMOUNT = r"(\d{1,3}(?:[ \xa0]\d{3})+|\d+(?:[.,]\d+)?)"


def job_id(url: str) -> str:
    m = re.search(r"/cv/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def salary(plain: str) -> dict:
    # only the sentence(s) after the salary heading, so other numbers are ignored
    m = re.search(r"(?:atlyginimas|užmokes|atlygis|salary).{0,250}?\d.{0,100}", plain, re.I)
    if not m or not re.search(r"€|\bEUR", m.group(0), re.I):
        return {}
    part = m.group(0)
    values = [float(v.replace(" ", "").replace("\xa0", "").replace(",", "."))
              for v in re.findall(AMOUNT, part)]
    values = [v for v in values if 3 <= v <= 30000][:2]
    if not values:
        return {}
    low, high = min(values), max(values)
    if len(values) == 1:
        if re.search(r"\biki\s+\d", part, re.I):
            low = None
        elif re.search(r"\bnuo\s+\d", part, re.I):
            high = None
    period = "month" if max(values) >= 300 else "hour"
    return {"salary_min": low, "salary_max": high, "salary_currency": "EUR", "salary_period": period}


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("article .entry-content")
    title = text(tree.css_first("h2.job-title"))
    if content is None or not title:
        raise ParseError("no job text")
    for node in content.css(".cv-back, .cv-forms-actions, .cv-forms, h2.job-title, form, script, style"):
        node.decompose()
    html = content.html or ""
    pay = salary(text(content))
    cut = CONTACT_HEADING.search(html)
    if cut:
        html = html[:cut.start()]
    html = PRIVATE.sub("", html)
    body = LexborHTMLParser(html).body  # closes the tags left open by the cut
    description = body.inner_html.strip() if body and text(body) else ""
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description, **pay,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    box = tree.css_first("div.cv-block, div.cv-list")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = {}
    for item in box.css(".cv-item"):
        a = item.css_first("a[href*='/cv/']")
        if a is None:
            raise ParseError("vacancy without a job link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        for more in a.css("span"):  # the "read more" label
            more.decompose()
        jobs[url] = ParsedJob(job_id(url), url, text(a))
    return ParseResult(list(jobs.values()), next_urls=[(url, "detail") for url in jobs])
