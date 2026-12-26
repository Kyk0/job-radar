"""Parser for the Taprogge career site (HRworks plugin)."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# Sentences naming a contact person, phone or e-mail
CONTACT = re.compile(
    r"Rückfragen|Fragen\b.*\b(Herr|Frau|unter|gerne)\b|Ansprechpartner|[\w.+-]+@[\w-]+\.\w+"
    r"|(\+\d{2}|\b0\d{2,5})[\s/()-]*\d{2,}[\s\d/-]{2,}",
    re.I,
)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    values = parse_qs(urlsplit(url).query).get("tx_hrworksapi_jobs[uuid]")
    if not values:
        raise ParseError(f"no job id in {url}")
    return values[0]


def clean(html: str) -> str:
    """Drop the <br>-separated parts of a paragraph that carry contact data."""
    def fix(m: re.Match) -> str:
        parts = re.split(r"<br\s*/?>", m.group(3))
        kept = [p for p in parts if not CONTACT.search(LexborHTMLParser(p).text())]
        if len(kept) == len(parts):
            return m.group(0)
        inner = "<br>".join(kept)
        if not LexborHTMLParser(inner).text().strip():
            return ""
        return f"<{m.group(1)}{m.group(2)}>{inner}</{m.group(1)}>"

    return re.sub(r"<(p|li)\b([^>]*)>(.*?)</\1>", fix, html, flags=re.S)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("h1.job-detail-hero__title") or tree.css_first(".job-detail__heading"))
    sections = tree.css(".job-detail__content section.job-detail__section")
    if not title or not sections:
        raise ParseError("no job title or text")
    info = {
        text(row.css_first(".job-detail__info-label")): text(row.css_first(".job-detail__info-value"))
        for row in tree.css(".job-detail__info-row")
    }
    employment = ", ".join(v for v in (info.get("Arbeitszeit"), info.get("Arbeitsverhältnis")) if v)
    job = ParsedJob(
        job_id(ctx.url), ctx.url, title,
        description_html=clean("".join(s.html for s in sections)),
        location_raw=text(tree.css_first(".job-detail__info-address")) or None,
        department=info.get("Tätigkeitsbereich") or None,
        employment_type=employment or None,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("[data-hrworks-results], .hrworks-jobs")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for item in box.css(".hrworks-job"):
        a = item.css_first(".hrworks-job__title a[href]")
        if a is None:
            raise ParseError("job without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        job = ParsedJob(job_id(url), url, text(a))
        # First meta line: "area · level · contract · hours"; second: address
        metas = [text(m) for m in item.css(".hrworks-job__meta")]
        for meta in metas:
            if "·" in meta:
                parts = [p.strip() for p in meta.split("·")]
                if len(parts) == 4:
                    job.department = parts[0]
                kinds = [p for p in parts if re.search(r"zeit\b|verhältnis|praktik|ausbildung|werkstudent", p, re.I)]
                job.employment_type = ", ".join(kinds) or None
            elif meta:
                job.location_raw = meta
        jobs.append(job)
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
