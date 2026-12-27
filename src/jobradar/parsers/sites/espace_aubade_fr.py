"""Parser for job.espace-aubade.fr."""
import re
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
JOB_PATH = re.compile(r"^/offres-emploi/([^/]+)/?$")


def text(node):
    return " ".join(node.text(separator=" ").split()) if node else ""


def date(value):
    m = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", value)
    if not m:
        return None
    try:
        return datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=UTC)
    except ValueError:
        return None


def fill(job, box):
    """Read the chips and the reference line, shared by list cards and the job sidebar."""
    for chip in box.css("p[title]"):
        value = (chip.attributes.get("title") or "").strip()
        if "€" in value:
            nums = [float(re.sub(r"\s", "", n).replace(",", "."))
                    for n in re.findall(r"\d+(?:\s\d{3})*(?:,\d+)?", value)]
            if nums:
                upper = value.lower().startswith("jusqu")
                job.salary_min = None if upper else nums[0]
                job.salary_max = nums[0] if upper else (nums[1] if len(nums) > 1 else None)
                job.salary_currency = "EUR"
                job.salary_period = ("month" if "mois" in value else "hour" if "heure" in value
                                     else "year" if re.search(r"\ban\b", value) else None)
        elif re.match(r"(\d{2,3}|2[AB]) - ", value):
            job.location_raw = value
        elif value and value.lower() != "selon profil":
            job.employment_type = value
    for node in box.css(".text-small"):
        m = re.match(r"(.+?) • .*Réf\s*:\s*(\S+)$", text(node))
        if m:
            job.department, job.requisition_id = m[1], m[2]


def parse_detail(tree, ctx):
    m = JOB_PATH.match(urlsplit(ctx.url).path)
    title = text(tree.css_first("h1"))
    content = tree.css_first('div[class*="tw-min-w-[820px]"]')
    side = tree.css_first('div[class*="lg:tw-sticky"]')
    if not (m and title and content and side):
        raise ParseError("not a job page")
    for node in content.css("img, button, form, script, style"):
        node.decompose()
    job = ParsedJob(m[1], ctx.url, title, description_html=content.html)
    fill(job, side)
    job.published_at = date(text(side))
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)

    host = urlsplit(ctx.url).netloc
    jobs = {}
    for a in tree.css("h3 a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        m = JOB_PATH.match(parts.path)
        if not m or parts.netloc != host or m[1] in jobs:
            continue
        job = ParsedJob(m[1], url, text(a))
        # climb to the smallest ancestor that is the whole card
        card = a.parent
        while card is not None and "Publié le" not in text(card):
            card = card.parent
        if card is not None and len(card.css("h3 a[href]")) == 1:
            fill(job, card)
            job.published_at = date(text(card).split("Publié le")[-1])
        jobs[m[1]] = job

    # the home page states the number of offers per brand
    counts = [int(m[1]) for n in tree.css('a[href*="/offres-emploi?corporation="] strong')
              if (m := re.match(r"(\d+)\s*offre", text(n)))]
    expected = sum(counts) if counts else None
    if not jobs:
        main = text(tree.css_first("main"))
        if not re.search(r"Aucune (offre|annonce)|(?<!\d)0 (offres?|annonces?|résultats?)\b", main, re.I) or expected:
            raise ParseError("no job list")

    pages = []
    if ctx.page_type == "listing":
        # the home page only shows the latest jobs; the full list is here
        pages.append(urljoin(ctx.url, "/offres-emploi"))
    for a in tree.css("a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        if parts.netloc == host and parts.path == "/offres-emploi" and re.search(r"(^|&)page=\d+", parts.query):
            pages.append(url)
    next_urls = [(u, "page") for u in dict.fromkeys(pages) if u != ctx.url]
    next_urls += [(j.url, "detail") for j in jobs.values()]
    return ParseResult(list(jobs.values()), complete=False, next_urls=next_urls, expected_count=expected)
