"""Parser for the Gebr. Heller career site (TalentSoft)."""
import re
from datetime import UTC, datetime
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def job_id(url: str) -> str:
    m = re.search(r"_(\d+)\.aspx", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def parse_list(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first(".listing-offres, .ts-related-offers, #cont_accueil_offres")
    if box is None:
        raise ParseError("no offer list")
    jobs = {}
    for item in box.css("li.ts-offer-list-item"):
        a = item.css_first("a.ts-offer-list-item__title-link")
        if a is None:
            raise ParseError("offer without link")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        info = item.css("ul.ts-offer-list-item__description li")
        place = item.css_first("ul.ts-offer-list-item__description li.noBorder")
        jobs[url] = ParsedJob(
            external_id=job_id(url), url=url, title=text(a),
            location_raw=text(place) or None,
            employment_type=(text(info[0]) or None) if len(info) > 1 else None,
        )
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])


def description(content: LexborNode) -> str:
    # Only advert fields: the page also lists the responsible HR person by name.
    parts = []
    fields = ("[id^='fldjobdescription_description'], [id^='fldapplicantcriteria_'], "
              "[id^='fldoffercustomblock']")
    for field in content.css(fields):
        head = field.prev
        while head is not None and head.tag != "h3":
            head = head.prev
        if head is not None:
            parts.append(f"<h3>{head.html.split('>', 1)[1]}")
        parts.append(field.html)
    out = "\n".join(parts)
    out = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", out)
    return re.sub(r"(\+\d{2}|\b0\d{2,4})[\s/()-]*\d[\d\s/()-]{4,}\d", "", out)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("#contenu-ficheoffre")
    title = text(tree.css_first("h1.ts-offer-page__title span"))
    if content is None or not title:
        raise ParseError("no job text")

    location = None
    marker = content.css_first("#fldlocation_joblocation")
    if marker is not None:
        node = marker.next
        while node is not None and node.tag not in ("div", "h2", "h3"):
            node = node.next
        street = text(node) if node is not None and node.tag == "div" else ""
        location = ", ".join(x for x in (text(marker), street) if x) or None

    meta = tree.css_first("meta[name='Description']")
    m = re.search(r"Datum: (\d{2}\.\d{2}\.\d{4})", (meta.attributes.get("content") or "") if meta else "")
    published = datetime.strptime(m.group(1), "%d.%m.%Y").replace(tzinfo=UTC) if m else None
    ref = re.search(r"Kennziffer: ([\w-]+)", (meta.attributes.get("content") or "") if meta else "")

    kind = [text(content.css_first(f"#fldjobdescription_{x}")) for x in ("contract", "jobtime")]
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description(content) or None,
        location_raw=location,
        department=text(content.css_first("#fldjobdescription_primaryprofile")) or None,
        employment_type=", ".join(x for x in kind if x) or None,
        requisition_id=ref.group(1) if ref else None,
        published_at=published,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
