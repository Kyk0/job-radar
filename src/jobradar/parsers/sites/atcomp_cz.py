"""Parser for the AT Computers career site (kariera.atcomp.cz)."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

HOST = "kariera.atcomp.cz"
EMAIL = re.compile(r"[\w.+-]+(?:@|&#0?64;)[\w-]+\.\w+|mailto:|tel:")
PHONE = re.compile(r"(?:\+42[01][\s\d]{9,}|\b\d{3} \d{3} \d{3}\b)")
CONTACT = re.compile(r"kontaktn[íi]\s+osob|^\s*kontakt\w*\s*:", re.I)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    slug = urlsplit(url).path.strip("/").split("/")[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def split_heading(value: str) -> tuple[str | None, str | None]:
    """'Obchod (Ostrava)' -> department, location; the brackets are optional."""
    m = re.fullmatch(r"(.*?)\s*\(([^()]*)\)", value)
    if m:
        return m.group(1) or None, m.group(2).strip() or None
    return value or None, None


def clean(block: str) -> str:
    """Drop the lines of a block that carry contact details."""
    if block.startswith(("<ul", "<ol")):
        tag = block[1:3]
        items = [li.html for li in LexborHTMLParser(block).css("li")]
        kept = [i for i in items if not (EMAIL.search(i) or PHONE.search(i))]
        return f"<{tag}>{''.join(kept)}</{tag}>" if len(kept) < len(items) else block
    lines = []
    changed = False
    for line in re.split(r"<br\s*/?>", block):
        plain = text(LexborHTMLParser(line).body)
        if CONTACT.search(plain):  # the name may follow on the next lines
            changed = True
            break
        if EMAIL.search(line) or PHONE.search(plain):
            changed = True
            continue
        lines.append(line)
    if not changed:
        return block
    rest = LexborHTMLParser("<br>".join(lines)).body
    return f"<p>{rest.inner_html}</p>" if text(rest) else ""


def field(content: LexborNode, label: str) -> str | None:
    """Value of a 'Label: value' line in the job text."""
    for node in content.css("p, li"):
        for line in re.split(r"<br\s*/?>", node.html):
            m = re.search(rf"(?:{label})\s*:\s*(.+)", text(LexborHTMLParser(line).body), re.I)
            if m:
                return m.group(1).strip()
    return None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("section.page .basic-content")
    if content is None:
        raise ParseError("no job text")
    heading = content.css_first("h2")
    title_node = content.css_first("h3")
    title = text(title_node) or text(tree.css_first("title")).split("|")[0].strip()
    if not title:
        raise ParseError("no job title")
    department, location = split_heading(text(heading))
    skip = [n.html for n in (heading, title_node) if n is not None]
    blocks = [clean(n.html) for n in content.iter() if n.html not in skip]
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html="\n".join(b for b in blocks if b),
        location_raw=location or field(content, "Místo výkonu práce|Místo"),
        department=department,
        employment_type=field(content, "Typ úvazku|Úvazek"),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#volne-mista .free-place-content")
    if box is None:
        raise ParseError("no job list")
    links = box.css(".free-place-position a[href]")
    if not links and box.css_first("a[href], h5") is not None:
        raise ParseError("job list markup changed")
    jobs: dict[str, ParsedJob] = {}
    for a in links:
        url = urljoin(ctx.url, (a.attributes.get("href") or "").strip())
        if urlsplit(url).hostname != HOST or not urlsplit(url).path.strip("/"):
            continue
        heading = a.css_first("h5")
        if heading is None:
            raise ParseError("job without heading")
        department, location = split_heading(text(heading.css_first("i")))
        for extra in heading.css("i, span"):
            extra.decompose()
        jobs[url] = ParsedJob(job_id(url), url, text(heading),
                              location_raw=location, department=department)
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])
