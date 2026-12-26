"""Parser for the Italpol Vigilanza career site (WordPress + Elementor)."""
import re
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
MONTHS = ("gennaio febbraio marzo aprile maggio giugno luglio agosto "
          "settembre ottobre novembre dicembre").split()


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/posizionposizionee/([^/]+)/?", urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def fields(root: LexborNode) -> dict[str, str]:
    """Label and value are consecutive heading widgets."""
    heads = [text(n) for n in root.css(".elementor-widget-heading .elementor-heading-title")]
    return {a.rstrip(": ").lower(): b for a, b in zip(heads, heads[1:])}


def italian_date(value: str) -> datetime | None:
    m = re.search(r"(\d{1,2})\s+([a-z]+)\s+(\d{4})", value.lower())
    if not m or m[2] not in MONTHS:
        return None
    return datetime(int(m[3]), MONTHS.index(m[2]) + 1, int(m[1]), tzinfo=UTC)


def scrub(value: str) -> str:
    """Remove contact emails and phone numbers."""
    value = re.sub(r"(mailto:|tel:)[^\"'\s>]*", "", value)
    value = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", value)
    return re.sub(r"(\+39[\s./-]*)?\b(0\d{1,3}|3\d{2})[\s./-]?\d{6,8}\b", "", value)


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    root = tree.css_first('[data-elementor-type="single-post"]')
    if root is None:
        raise ParseError("no job page body")
    title = text(root.css_first("h1") or tree.css_first("h1"))
    if not title:
        raise ParseError("no title")

    parts, started = [], False
    for w in root.css(".elementor-widget-heading, .elementor-widget-text-editor"):
        is_heading = "elementor-widget-heading" in (w.attributes.get("class") or "")
        label = text(w).lower()
        if is_heading and label.startswith("candidati"):
            break
        # everything before the description is the title and the metadata
        started = started or not is_heading or label.startswith("descrizione")
        if started:
            inner = w.css_first(".elementor-heading-title" if is_heading
                                else ".elementor-widget-container")
            if inner is not None:
                parts.append(inner.html)
    description = scrub("\n".join(parts)) or None

    info = fields(root)
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description,
        location_raw=info.get("luogo") or None,
        department=info.get("specializzazione") or None,
        published_at=italian_date(info.get("data di pubblicazione", "")),
    )
    plain = text(LexborHTMLParser(description or "").body)
    if job.location_raw is None:
        m = re.search(r"<strong>\s*Sede di lavoro:?\s*</strong>(?:\s|</p>|<p>|<br>)*(.*?)</p>",
                      description or "", re.S)
        if m:
            job.location_raw = text(LexborHTMLParser(m[1]).body) or None
    m = re.search(r"\bRAL\b[^€\d]{0,40}€?\s*(\d{2,3}\.\d{3})\s*(?:€\s*)?(?:[–—-]|a)\s*€?\s*(\d{2,3}\.\d{3})",
                  plain)
    if m:
        job.salary_min, job.salary_max = (float(v.replace(".", "")) for v in m.groups())
        job.salary_currency, job.salary_period = "EUR", "year"
    m = re.search(r"tempo (indeterminato/determinato|determinato/indeterminato|indeterminato|determinato)"
                  r"(,? (full|part)[ -]time)?", plain, re.I)
    if m:
        job.employment_type = m[0]
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)
    grid = tree.css_first(".elementor-widget-loop-grid")
    if grid is None:
        raise ParseError("no job list")
    jobs = []
    for item in grid.css(".e-loop-item.type-posizionposizionee"):
        if text(item.css_first(".elementor-button-text")).lower() == "chiusa":
            continue
        a = item.css_first("a[href*='/posizionposizionee/']")
        if a is None:
            raise ParseError("job card without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        info = fields(item)
        jobs.append(ParsedJob(job_id(url), url, text(a),
                              location_raw=info.get("luogo") or None,
                              department=info.get("specializzazione") or None))
    pages = [urljoin(ctx.url, a.attributes.get("href") or "") for a in grid.css("a.page-numbers[href]")]
    anchor = grid.css_first(".e-load-more-anchor[data-next-page]")
    if anchor is not None and anchor.attributes.get("data-next-page"):
        pages.append(urljoin(ctx.url, anchor.attributes["data-next-page"]))
    pages = list(dict.fromkeys(p for p in pages if p != ctx.url))
    next_urls = [(p, "page") for p in pages] + [(j.url, "detail") for j in jobs]
    return ParseResult(jobs, complete=not pages and ctx.page_type == "listing", next_urls=next_urls)
