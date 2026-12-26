"""Parser for the Binderholz career site."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# titles may contain "m/w/d", so the slug can hold slashes
JOB_PATH = re.compile(r"/karriere/offene-stellen/((?:fixstellen|lehrstellen)/[^?#]+?)/?(?:[?#]|$)")
REF = re.compile(r"Ref\w*\s*(?:number|nummer)\s*:?\s*([A-Z]{2}\s*-\s*\d+)", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+|\b00)\d[\d\s()/.-]{6,}\d")


def job_id(url: str) -> str:
    m = JOB_PATH.search(url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def reference(value: str) -> str | None:
    m = REF.search(value)
    return re.sub(r"\s", "", m.group(1)) if m else None


def clean(fragment: str) -> str:
    return PHONE.sub("", EMAIL.sub("", fragment))


def parse_list(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.tx-pwteaser-pi1")
    if box is None:
        raise ParseError("no job list")
    jobs: dict[str, ParsedJob] = {}
    for item in box.css("div.jobs-item"):
        a = item.css_first("a[href]")
        if a is None:
            continue
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        # other items link to the separate BSW portal
        if not JOB_PATH.search(url):
            continue
        title = text(item.css_first(".jobs-item-inner-left p"))
        if not title:
            raise ParseError(f"no title for {url}")
        place = item.css_first(".jobs-item-inner-right p")
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=title,
            location_raw=", ".join(place.text(separator="\n", strip=True).split("\n")) if place else None,
            requisition_id=reference(text(item.css_first(".jobs-item-inner-left"))),
        )
    # items exist but none matched: the URL scheme changed
    if not jobs and box.css_first("a[href*='/offene-stellen/']"):
        raise ParseError("job links not recognised")
    return ParseResult(list(jobs.values()), next_urls=[(u, "detail") for u in jobs])


def mail_location(tree: LexborHTMLParser) -> str | None:
    """The apply link's subject reads "<title> - <town>, <region> - <category>"."""
    for a in tree.css(".service-item a[href^='mailto:']"):
        query = urlsplit(a.attributes.get("href") or "").query
        parts = parse_qs(query).get("subject", [""])[0].split(" - ")
        if len(parts) >= 3:
            return parts[-2].strip() or None
    return None


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    location = employment = None
    box = tree.css_first("#main div.frame-type-netwerk_careerdetails")
    if box is not None:  # structured layout
        h1 = box.css_first("header h1")
        title = text(h1)
        gender = text(box.css_first("header em"))
        if title and gender and gender.lower() not in title.lower():
            title = f"{title} ({gender})"
        spans = [text(s) for s in box.css("header > span")]
        if spans:
            location = spans[0] or None
        if len(spans) > 1:
            employment = spans[1] or None
        ref = reference(text(box.css_first("header")))
        parts = box.css("[class^='netwerk_careerdetails-']")
        description = "".join(p.html or "" for p in parts)
    else:  # free text layout
        box = tree.css_first("#main div.intro-wrap")
        if box is None:
            raise ParseError("no job text")
        heading = text(box.css_first("header h1"))
        ref = reference(heading)
        title = re.sub(r"\s*[-–|,]?\s*Ref\w*\s*(?:number|nummer).*$", "", heading, flags=re.I)
        description = "".join(n.html or "" for n in box.iter() if n.tag != "header")
    if not title:
        raise ParseError("no title")
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=clean(description).strip() or None,
        location_raw=mail_location(tree) or location,
        employment_type=employment, requisition_id=ref,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    return parse_detail(tree, ctx) if ctx.page_type == "detail" else parse_list(tree, ctx)
