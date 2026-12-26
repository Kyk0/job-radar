"""Parser for the GFM GmbH Steyr career site (WordPress/Divi project portfolio)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
# headings of the sections that follow the job text (company blurb, contact, form)
END = re.compile(r"unser unternehmen|jetzt bewerben|draht zu gfm|kontakt", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if not parts:
        raise ParseError(f"no job id in {url}")
    return parts[-1]


def description(sections: list[LexborNode]) -> str:
    out = []
    for section in sections:
        # skip the title banner and the row of key facts
        if section.css_first(".et_pb_bg_layout_dark, .et_pb_column_1_3"):
            continue
        if any(END.search(text(h)) for h in section.css("h2, h3")) or section.css_first(
                "a[href^='mailto:'], a[href^='tel:'], form"):
            break
        for block in section.css(".et_pb_text_inner"):
            if block.css_first("a[href$='.pdf']"):
                continue
            if text(block):
                out.append(block.html)
    return re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "", "\n".join(out))


def detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("article .entry-content")
    if content is None:
        raise ParseError("no job content")
    title = text(content.css_first(".et_pb_bg_layout_dark h1, .et_pb_bg_layout_dark h2"))
    if not title:
        title = text(tree.css_first("title")).rsplit("|", 1)[0].strip()
    if not title:
        raise ParseError("no job title")

    facts = [t for t in (text(h) for h in content.css(".et_pb_column_1_3 h3")) if t]
    # the icon glyphs in front of each fact are not part of the value
    facts = [re.sub(r"^[^A-Za-zÄÖÜäöü0-9]*", "", f) for f in facts]
    kind = re.compile(r"vollzeit|teilzeit|geringfügig|lehr|praktik|ferial", re.I)
    employment = next((f for f in facts if kind.search(f)), None)
    location = facts[0] if facts and facts[0] != employment else None

    html = description(content.css(".et_pb_section"))
    job = ParsedJob(job_id(ctx.url), ctx.url, title, location_raw=location,
                    employment_type=employment, description_html=html or None)

    pay = re.search(r"(?:Mindest(?:gehalt|entgelt|lohn))[^€]{0,120}€\s*(\d[\d.]*(?:,\d+)?)"
                    r"(?:,-)?([^.]{0,60})", " ".join(content.text(separator=" ").split()))
    if pay:
        job.salary_min = float(pay.group(1).rstrip(".").replace(".", "").replace(",", "."))
        job.salary_currency = "EUR"
        unit = pay.group(2).lower()
        if "monat" in unit:
            job.salary_period = "month"
        elif "jahr" in unit or "jährlich" in unit:
            job.salary_period = "year"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return detail(tree, ctx)

    box = tree.css_first("div.et_pb_filterable_portfolio, div.et_pb_portfolio")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    items = box.css(".et_pb_portfolio_item")
    for item in items:
        a = item.css_first(".et_pb_module_header a[href]")
        if a is None:
            raise ParseError("job entry without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        jobs[url] = ParsedJob(job_id(url), url, text(a),
                              department=text(item.css_first(".post-meta a[rel~='tag']")) or None)
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
