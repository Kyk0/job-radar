"""Parser for the Nardini Klinikum career site (WordPress)."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

JOB_RE = re.compile(r"/stellenangebot/([^/?#]+)")
CONTACT_RE = re.compile(r"@|Tele?fon|Tel\.|Ansprechpartner|Rückfragen|\bFrau\b|\bHerrn?\b|\b0\d{3,4}[ /-]\d")
BOILERPLATE_RE = re.compile(r"^(Das Nardini Klinikum,? (ist|mit den Standorten)|Mit \d+ Ausbildungsplätzen)")


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_RE.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def location(s: str) -> str | None:
    cities = []
    if re.search(r"Landstuhl|\bLS\b|_LS\b", s):
        cities.append("Landstuhl")
    if re.search(r"Zweibrücken|\bZW\b|_ZW\b", s):
        cities.append("Zweibrücken")
    return ", ".join(cities) or None


def employment(s: str) -> str | None:
    found = []
    for label, pattern in (("Vollzeit", r"Vollzeit|Voll-"), ("Teilzeit", r"Teilzeit|Teil-"),
                           ("geringfügig", r"geringfügig|Minijob"), ("Ausbildung", r"\bAusbildung (zum|zur|Kauf|als)\b|Auszubildende")):
        if re.search(pattern, s):
            found.append(label)
    return ", ".join(found) or None


def description(article) -> str:
    parts = []
    node = article.child
    while node is not None:
        tag, s = node.tag, text(node)
        classes = node.attributes.get("class") or ""
        # everything from the "apply now" heading on is contact data
        if re.fullmatch(r"h[2-6]|p", tag) and re.search(r"(freuen uns (auf|über) Ihre Bewerbung|Interesse geweckt)", s) and len(s) < 80:
            break
        skip = (tag in ("h1", "-text", "-comment", "script", "style", "form")
                or "gallery" in classes or "button" in classes
                or s.startswith("Modern. Mittendrin") or BOILERPLATE_RE.search(s)
                or CONTACT_RE.search(s) or "Anfahrtsbeschreibung" == s or not s)
        if not skip:
            parts.append(node.html)
        node = node.next
    return "\n".join(parts)


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    article = tree.css_first("article.posts-article:not(.posts-article-archive)")
    title = text(article.css_first("h1")) if article else ""
    if not title:
        raise ParseError("no job article")
    body = description(article)
    plain = text(LexborHTMLParser(body).body) if body else ""
    # the intro before the first heading names the site and working time of this job
    intro = plain
    first_heading = re.search(r"<h[2-6]", body)
    if first_heading:
        intro = text(LexborHTMLParser(body[:first_heading.start()]).body)
    published = updated = None
    for script in tree.css('script[type="application/ld+json"]'):
        raw = script.text()
        pub = re.search(r'"datePublished"\s*:\s*"([^"]+)"', raw)
        mod = re.search(r'"dateModified"\s*:\s*"([^"]+)"', raw)
        if pub:
            published = parse_date(pub.group(1))
        if mod:
            updated = parse_date(mod.group(1))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title, description_html=body or None,
        location_raw=location(f"{title} {intro}"), employment_type=employment(f"{title} {intro}"),
        published_at=published, updated_at=updated,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("div.blog-posts")
    if box is None or box.css_first(".posts-title, article.posts-article-archive") is None:
        raise ParseError("no job list")
    jobs = []
    for article in box.css("article.posts-article-archive"):
        a = article.css_first(".article-title a[href]")
        if a is None:
            raise ParseError("job entry without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        title = text(a)
        summary = f"{title} {text(article.css_first('p'))}"
        jobs.append(ParsedJob(job_id(url), url, title, location_raw=location(summary),
                              employment_type=employment(summary)))
    pages = []
    for a in box.css("a.page-numbers[href]"):
        url = re.sub(r"/page/1/?$", "/", urljoin(ctx.url, a.attributes.get("href") or ""))
        if url != ctx.url and url not in pages:
            pages.append(url)
    next_urls = [(u, "page") for u in pages] + [(j.url, "detail") for j in jobs]
    return ParseResult(jobs, complete=not pages, next_urls=next_urls)
