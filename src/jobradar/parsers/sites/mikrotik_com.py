"""Parser for the MikroTik (LV) career site, darbs.mikrotik.com."""
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"


def clean(value: str) -> str:
    return " ".join(value.split())


def text(node) -> str:
    return clean(node.text(separator=" ")) if node else ""


def job_id(url: str) -> str:
    m = re.search(r"/vakance/([^/?#]+?)(?:\.html)?/?(?:[?#]|$)", url)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def set_salary(job: ParsedJob, value: str, period: str = "month") -> None:
    if "€" not in value and "EUR" not in value:
        return
    # thousands may be written with a space: "4 000"
    found = re.findall(r"\d{1,3}(?: \d{3})+|\d+", clean(value))
    nums = [float(n.replace(" ", "")) for n in found]
    if not nums:
        return
    low, high = nums[0], nums[1] if len(nums) > 1 else None
    if len(nums) == 1:
        words = clean(value).lower()
        if words.startswith("līdz"):  # "up to"
            low, high = None, nums[0]
        elif not words.startswith("no "):  # fixed amount, not "from"
            high = nums[0]
    job.salary_min, job.salary_max = low, high
    job.salary_currency, job.salary_period = "EUR", period


def sidebar_fields(tree) -> dict:
    """Each bold label is followed by its value as loose text, up to the next element."""
    fields = {}
    for label in tree.css(".sidebar div.fw-bold"):
        parts, node = [], label.next
        while node is not None and node.tag in ("-text", "br", "-comment"):
            if node.tag == "-text":
                parts.append(node.text())
            node = node.next
        fields[text(label).lower()] = clean(" ".join(parts))
    return fields


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    title = text(tree.css_first(".page-title h1"))
    content = tree.css_first("div.col-lg-8.order-lg-1")
    if not title or content is None or not text(content):
        raise ParseError("no job title or text")
    for node in content.css("form, script, style, a[href^='mailto:'], a[href^='tel:']"):
        node.decompose()
    for node in content.css("h2, p"):
        if not text(node) and node.css_first("img") is None:
            node.decompose()
    # contact e-mails and phones written as plain text
    description = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\+371[\s\d]{8,}", "", content.html)
    job = ParsedJob(job_id(ctx.url), ctx.url, title, description_html=description)
    for label, value in sidebar_fields(tree).items():
        if not value:
            continue
        if label.startswith("darba veids"):
            job.employment_type = value
        elif label.startswith("adrese"):
            job.location_raw = value
        elif "alga" in label:
            set_salary(job, value, "hour" if "stund" in label else "month")
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("#vakances")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = {}
    for row in box.css("div.job"):
        link = row.css_first("a[href*='/vakance/']")
        if link is None:
            raise ParseError("job row without a job link")
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        title = text(link.css_first("span.f-24"))
        if not title:
            raise ParseError(f"no title for {url}")
        job = ParsedJob(job_id(url), url, title)
        # second line: "<employment type>: <salary> *"
        kind, sep, pay = text(link.css_first("span.f-24 ~ span")).partition(":")
        if sep:
            job.employment_type = kind.strip() or None
            set_salary(job, pay)
        jobs[job.external_id] = job
    if not jobs and box.css_first("a[href*='/vakance/']") is not None:
        raise ParseError("job links found but no job rows")
    found_jobs = list(jobs.values())
    return ParseResult(found_jobs, next_urls=[(j.url, "detail") for j in found_jobs])
