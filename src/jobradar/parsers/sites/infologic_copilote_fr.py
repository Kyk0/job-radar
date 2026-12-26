"""Infologic (FR): WordPress + Elementor job category."""
import re
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
          "septembre", "octobre", "novembre", "décembre"]
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(?<!\d)(\+33\s?|0)[1-9]([\s.-]?\d{2}){4}(?!\d)")


def text(node):
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url):
    m = re.search(r"/offres-d-emploi/([^/?#]+)/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def french_date(value):
    m = re.search(r"(\d{1,2})(?:er)?\s+(\w+)\s+(\d{4})", value.lower())
    if not m or m.group(2) not in MONTHS:
        return None
    return datetime(int(m.group(3)), MONTHS.index(m.group(2)) + 1, int(m.group(1)), tzinfo=UTC)


def parse_detail(tree, ctx):
    post = tree.css_first("div[data-elementor-type='wp-post']")
    title = text(post.css_first("h1") if post else None)
    if not title:
        raise ParseError("no job text")
    location = contract = None
    for h in post.css("h2"):
        m = re.match(r"Type de poste\s*:\s*(.+)", text(h), re.I)
        if m:
            parts = re.split(r"\s+[-–—]\s+", m.group(1), maxsplit=1)
            contract = parts[0]
            location = parts[1] if len(parts) > 1 else None
            break
    published = None
    for script in tree.css("script[type='application/ld+json']"):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            published = parse_date(m.group(1))
            break

    # Drop the title banner and the contact column (it names where to apply).
    for section in post.css("section.elementor-top-section"):
        if section.css_first("h1"):
            section.decompose()
    for column in post.css("div.elementor-top-column"):
        if any(text(h).lower().startswith("contact") for h in column.css("h2, h3")):
            column.decompose()
    for node in post.css("img, form, script, style, .elementor-widget-button, .elementor-shape"):
        node.decompose()
    # Rebuild from the content widgets to leave out the layout wrappers.
    pieces = []
    for widget in post.css("div.elementor-widget"):
        box = widget.css_first("div.elementor-widget-container")
        kind = widget.attributes.get("data-widget_type") or ""
        if box is None or kind.startswith("divider") or not text(box):
            continue
        if "headline" in kind or kind.startswith("heading"):
            pieces.append(f"<h3>{box.text(separator=' ').strip()}</h3>".replace("\n", " "))
        else:
            pieces.append(box.inner_html.strip())
    description = PHONE.sub("", EMAIL.sub("", "\n".join(pieces)))

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, description_html=description or None,
        location_raw=location, employment_type=contract, published_at=published,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div[data-widget_type^='archive-posts']")
    if box is None:
        raise ParseError("no job list")
    jobs = {}
    for article in box.css("article.elementor-post"):
        a = article.css_first(".elementor-post__title a[href]")
        if a is None:
            raise ParseError("job card without title link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        jobs[url] = ParsedJob(job_id(url), url, text(a),
                              published_at=french_date(text(article.css_first(".elementor-post-date"))))
    pages = [urljoin(ctx.url, a.attributes.get("href") or "")
             for a in box.css("nav.elementor-pagination a[href]")]
    next_urls = [(u, "page") for u in dict.fromkeys(pages) if u != ctx.url]
    next_urls += [(u, "detail") for u in jobs]
    return ParseResult(list(jobs.values()), complete=not pages, next_urls=next_urls)
