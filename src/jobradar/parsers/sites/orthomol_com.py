import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParsedJob, ParseContext, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"/stellenangebote/detail/([^/?#]+?)/?$")
# Lines with an email address or phone number would leak contact persons
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|(?:\+49|\b0\d{2,5})[\s/()-]*\d[\d\s/()-]{4,}")


def _external_id(url):
    match = JOB_PATH.search(urlsplit(url).path)
    if not match:
        return None
    slug = match.group(1)
    number = re.search(r"-(\d+)$", slug)
    return number.group(1) if number else slug


def _text(node):
    return " ".join(node.text(separator=" ").split())


def _facts(node):
    """The labelled items (hidden label followed by value) of a job."""
    facts = {}
    for item in node.css("li"):
        label = item.css_first("span.visually-hidden")
        if label is None:
            continue
        name = _text(label)
        value = _text(item).removeprefix(name).strip()
        if value:
            facts[name.rstrip(":")] = value
    return facts


def _job(url, title, facts):
    kinds = [facts.get("Vertragsart"), facts.get("Art der Einstellung")]
    return ParsedJob(
        external_id=_external_id(url),
        url=url,
        title=title,
        location_raw=facts.get("Ort"),
        employment_type=", ".join(k for k in kinds if k) or None,
    )


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", "replace"))
    if ctx.page_type == "detail":
        return _detail(tree, ctx)

    container = tree.css_first("ul.joboffers-overview")
    if container is None:
        raise ParseError("job list not found")
    jobs = {}
    boxes = container.css("li.joboffers-box")
    for box in boxes:
        link = box.css_first("h3 a[href]")
        if link is None:
            raise ParseError("job box without title link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if urlsplit(url).netloc != urlsplit(ctx.url).netloc:
            continue
        title = _text(link)
        if _external_id(url) and title:
            jobs[url] = _job(url, title, _facts(box))
    if boxes and not jobs:
        raise ParseError("no job could be read from the list")
    return ParseResult(jobs=list(jobs.values()), next_urls=[(url, "detail") for url in jobs])


def _detail(tree, ctx):
    article = tree.css_first("article.joboffers")
    heading = article.css_first("h1") if article else None
    if heading is None or not _external_id(ctx.url):
        raise ParseError("job page not recognised")
    head = article.css_first(".joboffers-head")
    job = _job(ctx.url, _text(heading), _facts(head) if head else {})
    content = article.css_first("#joboffer-content")
    if content is not None:
        for node in content.css("script, style, form, button, picture, img"):
            node.decompose()
        for node in content.css("p, li"):
            if CONTACT.search(node.text()):
                node.decompose()
        if _text(content):
            job.description_html = content.html
    return ParseResult(jobs=[job])
