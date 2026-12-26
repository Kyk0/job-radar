"""Parser for kariera-hyundai.cz (Next.js; job data sits in the streamed RSC payload)."""
import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def clean(value: str) -> str:
    return " ".join(value.split())


def job_id(url: str) -> str:
    m = re.search(r"/volne-pozice/([^/?#]+)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def payload(tree: LexborHTMLParser) -> str:
    chunks = []
    for script in tree.css("script"):
        m = re.match(r"\s*self\.__next_f\.push\((\[.*\])\)\s*;?\s*$", script.text() or "", re.S)
        if m:
            data = json.loads(m.group(1))
            if len(data) > 1 and isinstance(data[1], str):
                chunks.append(data[1])
    return "".join(chunks)


def employment(badges: list[str]) -> str | None:
    pattern = r"úvazek|stáž|brigád|dohod|\bDP[PČ]\b"
    return next((b for b in badges if re.search(pattern, b, re.I)), None)


def make_job(url: str, title: str, badges: list[str], **extra) -> ParsedJob:
    # badges are: category, department, employment type
    return ParsedJob(job_id(url), url, clean(title),
                     department=badges[1] if len(badges) >= 3 else None,
                     employment_type=employment(badges), **extra)


def description(stream: str) -> str | None:
    decoder = json.JSONDecoder()
    for m in re.finditer(r'"description":(?=")', stream):
        value = decoder.raw_decode(stream, m.end())[0]
        # long texts are stored as separate rows and referenced as "$<row id>"
        ref = re.fullmatch(r"\$([0-9a-f]+)", value)
        if ref:
            row = re.search(rf"(?:^|\n|>){ref.group(1)}:T([0-9a-f]+),", stream)
            if not row:
                continue
            size = int(row.group(1), 16)  # length is in UTF-8 bytes
            value = stream[row.end():].encode()[:size].decode(errors="ignore")
        if re.search(r"<(p|ul|ol|li|h\d|div)\b", value):
            return value
    return None


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    stream = payload(tree)
    if ctx.page_type == "detail":
        heading = tree.css_first("main h1")
        if heading is None:
            raise ParseError("no job heading")
        banner = heading.parent
        badges = [clean(p.text()) for p in banner.css("[class*='_badge'] ")
                  if p.tag == "p"]
        job = make_job(ctx.url, heading.text(), badges, description_html=description(stream))
        return ParseResult([job], complete=False)

    start = re.search(r'"initialJobs":(?=\[)', stream)
    if not start:
        raise ParseError("no job list")
    items = json.JSONDecoder().raw_decode(stream, start.end())[0]
    jobs = []
    for item in items:
        url = urljoin(ctx.url, item["href"])
        badges = [clean(f["title"]) for f in item.get("filters") or []]
        jobs.append(make_job(url, item["title"], badges))
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
