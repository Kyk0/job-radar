"""Parser for the DoDo Group (CZ) career site."""
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

JOB_PATH = re.compile(r"/careers/jobs/([^/]+)/?$")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    # the numeric prefix survives a title (slug) change
    number = re.match(r"(\d+)(?:-|$)", m.group(1))
    return number.group(1) if number else m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def workplace(value: str) -> str | None:
    v = value.lower()
    office = "kancelář" in v
    home = "home office" in v or "remote" in v or "z domova" in v
    if office and home or "hybrid" in v:
        return "hybrid"
    if home:
        return "remote"
    return "onsite" if office else None


def parse_listing(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("section#pozice")
    if box is None:
        raise ParseError("no job list")
    jobs = []
    for a in box.css("a[href*='/careers/jobs/']"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        job = ParsedJob(job_id(url), url, text(a.css_first("h3")))
        for p in a.css("p"):
            parts = [s.strip() for s in text(p).split("·")]
            if len(parts) > 1:  # "place · work mode · contract"
                job.location_raw = parts[0] or None
                job.workplace = workplace(parts[1])
                if len(parts) > 2:
                    job.employment_type = parts[-1] or None
            else:  # label above the title
                job.department = parts[0] or None
        jobs.append(job)
    heading = text(box.css_first("h2"))
    count = re.search(r"(\d+)\s+(?:otevřen|pozic)", heading)
    expected = int(count.group(1)) if count else None
    if not jobs and expected != 0 and not re.search(r"(?i)žádn|nemáme", text(box)):
        raise ParseError("job list is empty without saying so")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs], expected_count=expected)


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first("main h1"))
    if not title or tree.css_first("main form, main dl, main #apply") is None:
        raise ParseError("not a job page")
    facts = {text(dt).lower(): text(dt.parent.css_first("dd")) for dt in tree.css("main dl dt")}

    chunks = []
    lead = tree.css_first("main header h1 ~ p")
    if lead is not None:
        chunks.append(lead.html)
    for section in tree.css("main > div > section"):
        # skip facts table, company values, application form and other jobs
        if section.css_first("dl, form, #careers-values, a[href*='/careers/jobs/']") is not None:
            continue
        chunks.append(section.html)
    description = re.sub(r'\s(?:class|data-[\w-]+)="[^"]*"', "", "\n".join(chunks))
    description = re.sub(r"<a\s[^>]*href=\"(?:mailto|tel):.*?</a>", "", description, flags=re.S)
    description = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\+\d{3}(?:[\s\xa0]|&nbsp;)?(?:\d(?:[\s\xa0]|&nbsp;)?){9}",
                         "", description)

    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description or None,
        location_raw=facts.get("lokalita") or None,
        workplace=workplace(facts.get("režim práce", "")),
        employment_type=facts.get("úvazek") or None,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_listing(tree, ctx)
