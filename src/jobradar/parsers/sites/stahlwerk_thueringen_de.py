"""Parser for karriere.stahlwerk-thueringen.de (WordPress + Elementor)."""
import html
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"


def job_id(url: str) -> str:
    slug = urlsplit(url).path.strip("/").split("/")[-1]
    if not slug:
        raise ParseError(f"no job id in {url}")
    return slug


def text(node: LexborNode | None) -> str:
    if node is None:
        return ""
    # no separator: titles contain inline tags and soft hyphens inside words
    return " ".join(node.text().replace("\xad", "").split())


def parse_list(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.e-n-tabs-content")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for card in box.css("div.elementor-widget-call-to-action"):
        link = card.css_first("a[href]")
        title = text(card.css_first(".elementor-cta__title"))
        if link is None or not title:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        parts = urlsplit(url)
        if parts.netloc != urlsplit(ctx.url).netloc or not parts.path.strip("/"):
            continue  # mailto "apply" boxes and external links
        # "Festanstellung | ab sofort | Vollzeit": the middle part is the start date
        facts = [f.strip() for f in text(card.css_first(".elementor-cta__description")).split("|")]
        kinds = [f for f in facts if f and not re.match(r"(?i)ab\b|zum\b|\d", f)]
        jobs[url] = ParsedJob(job_id(url), url, title, employment_type=", ".join(kinds) or None)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def meta_value(page: LexborNode, icon: str) -> str | None:
    for item in page.css("li.elementor-icon-list-item"):
        if item.css_first(f"i.{icon}"):
            node = item.css_first(".elementor-icon-list-text")
            if node is not None:
                return " ".join(node.text(separator=" ").split()) or None
    return None


def description(page: LexborNode) -> str:
    out: list[str] = []
    # the application boxes hold the contact person
    for node in page.css("[id^='bewerben']"):
        node.decompose()
    for widget in page.css("div.elementor-widget"):
        kind = (widget.attributes.get("data-widget_type") or "").split(".")[0]
        if kind == "heading":
            heading = widget.css_first("h2, h3, h4")
            title = text(heading)
            if "Stahlwerk Thüringen" in title:
                break  # company profile and everything after it
            if title:
                out.append(f"<h3>{html.escape(title)}</h3>")
        elif kind in ("text-editor", "accordion", "icon-list", "icon-box", "image-box"):
            if widget.css_first("i.wppb-font-map-location, a[href^='mailto:'], a[href^='tel:']"):
                continue  # fact bar or contact data
            if kind == "accordion":
                for part in widget.css(".elementor-accordion-title, .elementor-tab-content"):
                    out.append(f"<p>{html.escape(text(part))}</p>")
            elif kind == "icon-list":
                items = [text(i) for i in widget.css(".elementor-icon-list-text")]
                out.append("<ul>" + "".join(f"<li>{html.escape(i)}</li>" for i in items if i) + "</ul>")
            else:
                out += [f"<p>{html.escape(text(n))}</p>" for n in widget.css("p, li, .elementor-icon-box-title, .elementor-image-box-title") if text(n)]
    return re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "", "\n".join(out))


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    page = tree.css_first("div[data-elementor-type='wp-page']")
    # overview pages have no fact bar with a location
    if page is None or page.css_first("i.wppb-font-map-location") is None:
        raise ParseError("not a job page")
    title = text(page.css_first("h1"))
    if not title:
        raise ParseError("no title")
    if "m/w" not in title and any(text(p) == "(m/w/d)" for p in page.css("p.elementor-heading-title")):
        title += " (m/w/d)"
    published = None
    for script in tree.css("script[type='application/ld+json']"):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.text())
        if m:
            published = parse_date(m.group(1))
            break
    location = meta_value(page, "wppb-font-map-location")
    employment = meta_value(page, "wppb-font-clock")
    department = meta_value(page, "wppb-font-suitcase")
    body = description(page)
    return ParseResult([ParsedJob(
        job_id(ctx.url), ctx.url, title, location_raw=location, description_html=body,
        employment_type=employment, department=department, published_at=published,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
