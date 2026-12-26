"""Parser for the Metrostav (CZ) career site."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

LIST_PATH = "/cs/kariera/volne-pozice"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(\+\s?42[01][\s\u00a0]*)?(?<!\d)\d{3}[\s\u00a0]?\d{3}[\s\u00a0]?\d{3}(?!\d)")


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/volne-pozice/[^/?#]*?-(\d+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("main header h1"))
    if not title:
        raise ParseError("no job title")
    facts = {}
    for dt in tree.css("main aside dl dt"):
        facts[text(dt)] = text(dt.parent.css_first("dd"))

    # The intro sits in the header; everything else is in the column next to the sidebar.
    # Take all blocks of both, whatever their headings or tags are.
    header = tree.css_first("main header h1").parent
    while header is not None and header.tag != "header":
        header = header.parent
    blocks = []
    if header is not None:
        # The title group (with the h1) and the label list are not job text.
        blocks = [n for n in header.iter()
                  if n.tag not in ("a", "button", "ul") and not n.css_first("h1")
                  and n.tag != "h1"]
    aside = tree.css_first("main aside")
    if aside is not None:
        for column in aside.parent.iter():
            if column.tag != "aside":
                blocks += list(column.iter())

    parts = []
    for block in blocks:
        for extra in block.css("button, img, form, script, style, a[href$='/volne-pozice']"):
            extra.decompose()
        # "O společnosti" is general company text, not this job.
        if text(block) and text(block.css_first("h2")) != "O společnosti":
            parts.append(block.html)

    description = "\n".join(parts)
    # Drop whole paragraphs with contact data, then anything left over.
    description = re.sub(
        r"<(p|li)\b[^>]*>(?:(?!</\1>).)*?</\1>",
        lambda m: "" if EMAIL.search(m.group(0)) or PHONE.search(m.group(0)) else m.group(0),
        description, flags=re.S)
    description = PHONE.sub("", EMAIL.sub("", description))

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        location_raw=facts.get("Místo výkonu práce") or None,
        employment_type=facts.get("Typ úvazku") or None,
        department=facts.get("Společnost") or None,
    )], complete=False, company_name="Metrostav")


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    count = None
    for p in tree.css("main p"):
        m = re.fullmatch(r"Počet nabídek\s*(\d[\d\s]*)", text(p))
        if m:
            count = int("".join(m.group(1).split()))
            break
    if count is None:
        raise ParseError("no vacancy list")

    jobs = []
    for card in tree.css("main article"):
        a = card.css_first(f"h2 a[href*='{LIST_PATH}/']")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        # Card layout: a badge with the employment type, then company and location paragraphs.
        company = card.css_first("p.font-medium")
        location = card.css_first("p.text-career-muted span")
        jobs.append(ParsedJob(
            job_id(url), url, text(a),
            location_raw=text(location) or None,
            department=text(company) or None,
            employment_type=text(card.css_first("h2 + div span")) or None,
        ))
    if count and not jobs and "page=" not in ctx.url:
        raise ParseError("jobs are counted but none found")

    # The pager elides middle pages, so build every page up to the highest one.
    last = 1
    for a in tree.css("main nav a[href*='page=']"):
        m = re.search(r"[?&]page=(\d+)", a.attributes.get("href") or "")
        if m:
            last = max(last, int(m.group(1)))
    base = urljoin(ctx.url, LIST_PATH)
    next_urls = [(f"{base}?page={n}", "page") for n in range(2, last + 1)]
    next_urls = [n for n in next_urls if n[0] != ctx.url]
    next_urls += [(j.url, "detail") for j in jobs]
    return ParseResult(jobs, complete=last == 1, next_urls=next_urls,
                       company_name="Metrostav", expected_count=count)
