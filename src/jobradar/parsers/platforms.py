"""Parsers for the public JSON/XML feeds of hiring platforms."""

from __future__ import annotations

import html
import json
import re
from typing import Any
from xml.etree import ElementTree

from .base import ParseContext, ParsedJob, ParseError, ParseResult, number, parse_date


def _json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError as e:
        raise ParseError(f"not JSON: {e}") from e


def _join(*parts: Any) -> str | None:
    out = ", ".join(dict.fromkeys(str(p).strip() for p in parts if p and str(p).strip()))
    return out or None


def greenhouse(body: bytes, ctx: ParseContext) -> ParseResult:
    data = _json(body)
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ParseError("no 'jobs' list")
    jobs = []
    for j in data["jobs"]:
        jobs.append(ParsedJob(
            external_id=str(j["id"]),
            url=j["absolute_url"],
            title=j["title"],
            location_raw=(j.get("location") or {}).get("name"),
            description_html=html.unescape(j.get("content") or ""),
            department=_join(*[d["name"] for d in j.get("departments") or []]),
            # Several posts of one opening share internal_job_id.
            requisition_id=str(j["internal_job_id"]) if j.get("internal_job_id") else None,
            published_at=parse_date(j.get("first_published")),
            updated_at=parse_date(j.get("updated_at")),
        ))
    name = next((j.get("company_name") for j in data["jobs"] if j.get("company_name")), None)
    total = (data.get("meta") or {}).get("total")
    return ParseResult(jobs, complete=total in (None, len(jobs)), company_name=name,
                       expected_count=total)


def lever(body: bytes, ctx: ParseContext) -> ParseResult:
    data = _json(body)
    if not isinstance(data, list):
        raise ParseError("not a list of postings")
    jobs = []
    for j in data:
        cat = j.get("categories") or {}
        lists = "".join(f"<h3>{x.get('text', '')}</h3><ul>{x.get('content', '')}</ul>"
                        for x in j.get("lists") or [])
        salary = j.get("salaryRange") or {}
        jobs.append(ParsedJob(
            external_id=j["id"], url=j["hostedUrl"], title=j["text"],
            location_raw=_join(*(cat.get("allLocations") or [cat.get("location")])),
            description_html=(j.get("description") or "") + lists + (j.get("additional") or ""),
            country=j.get("country"), workplace=j.get("workplaceType"),
            department=_join(cat.get("department"), cat.get("team")),
            employment_type=cat.get("commitment"),
            salary_min=number(salary.get("min")), salary_max=number(salary.get("max")),
            salary_currency=salary.get("currency"), salary_period=salary.get("interval"),
            published_at=parse_date(j.get("createdAt")),
        ))
    return ParseResult(jobs)


def ashby(body: bytes, ctx: ParseContext) -> ParseResult:
    data = _json(body)
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ParseError("no 'jobs' list")
    jobs = []
    for j in data["jobs"]:
        if j.get("isListed") is False:
            continue
        address = (j.get("address") or {}).get("postalAddress") or {}
        others = [x.get("location") for x in j.get("secondaryLocations") or []]
        pay: dict[str, Any] = next(
            (c for c in (j.get("compensation") or {}).get("summaryComponents") or []
             if c.get("compensationType") == "Salary"), {})
        jobs.append(ParsedJob(
            external_id=j["id"], url=j["jobUrl"], title=j["title"],
            location_raw=_join(j.get("location"), *others),
            country=address.get("addressCountry"),
            description_html=j.get("descriptionHtml") or j.get("descriptionPlain"),
            workplace=j.get("workplaceType") or ("remote" if j.get("isRemote") else None),
            department=_join(j.get("department"), j.get("team")),
            employment_type=j.get("employmentType"),
            salary_min=number(pay.get("minValue")), salary_max=number(pay.get("maxValue")),
            salary_currency=pay.get("currencyCode"), salary_period=pay.get("interval"),
            published_at=parse_date(j.get("publishedAt")),
        ))
    return ParseResult(jobs)


def recruitee(body: bytes, ctx: ParseContext) -> ParseResult:
    data = _json(body)
    if not isinstance(data, dict) or not isinstance(data.get("offers"), list):
        raise ParseError("no 'offers' list")
    jobs = []
    for j in data["offers"]:
        pay = j.get("salary") or {}
        flags = [n for n, k in (("remote", "remote"), ("hybrid", "hybrid"), ("onsite", "on_site"))
                 if j.get(k)]
        jobs.append(ParsedJob(
            external_id=str(j["id"]), url=j["careers_url"], title=j["title"],
            location_raw=_join(j.get("city"), j.get("country")) or j.get("location"),
            country=j.get("country_code"),
            description_html=(j.get("description") or "") + (j.get("requirements") or ""),
            workplace="hybrid" if "hybrid" in flags else (flags[0] if flags else None),
            department=j.get("department"), employment_type=j.get("employment_type_code"),
            salary_min=number(pay.get("min")), salary_max=number(pay.get("max")),
            salary_currency=pay.get("currency"), salary_period=pay.get("period"),
            published_at=parse_date(j.get("published_at") or j.get("created_at")),
            updated_at=parse_date(j.get("updated_at")),
        ))
    name = next((j.get("company_name") for j in data["offers"] if j.get("company_name")), None)
    return ParseResult(jobs, company_name=name)


def _xml(body: bytes) -> ElementTree.Element:
    # The feeds need no DTD. Refusing one keeps entity expansion attacks out.
    if b"<!DOCTYPE" in body[:2000] or b"<!ENTITY" in body[:2000]:
        raise ParseError("unexpected DTD in XML")
    try:
        return ElementTree.fromstring(body)
    except ElementTree.ParseError as e:
        raise ParseError(f"bad XML: {e}") from e


def personio(body: bytes, ctx: ParseContext) -> ParseResult:
    root = _xml(body)
    if root.tag != "workzag-jobs":
        raise ParseError(f"unexpected root {root.tag}")
    base = re.sub(r"/xml.*$", "", ctx.url)
    jobs = []
    for p in root.findall("position"):
        def get(tag: str, node: ElementTree.Element = p) -> str | None:
            return (node.findtext(tag) or "").strip() or None

        job_id, title = get("id"), get("name")
        if not job_id or not title:
            raise ParseError("position without id or name")
        parts = [f"<h3>{d.findtext('name') or ''}</h3>{d.findtext('value') or ''}"
                 for d in p.findall("jobDescriptions/jobDescription")]
        jobs.append(ParsedJob(
            external_id=job_id, url=f"{base}/job/{job_id}", title=title,
            location_raw=_join(get("office"), *[o.text for o in p.findall("additionalOffices/office")]),
            description_html="".join(parts), department=get("department"),
            employment_type=_join(get("employmentType"), get("schedule")),
            published_at=parse_date(get("createdAt")),
        ))
    return ParseResult(jobs)


def teamtailor(body: bytes, ctx: ParseContext) -> ParseResult:
    root = _xml(body)
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ParseError("not an RSS feed")
    ns = {"tt": "https://teamtailor.com/locations"}
    jobs = []
    for item in channel.findall("item"):
        link = (item.findtext("link") or "").strip()
        m = re.search(r"/jobs/(\d+)", link)
        if not m:
            continue
        places = [_join(x.findtext("tt:city", None, ns), x.findtext("tt:country", None, ns))
                  for x in item.findall("tt:locations/tt:location", ns)]
        status = (item.findtext("remoteStatus") or "").lower()
        jobs.append(ParsedJob(
            external_id=m.group(1), url=link, title=(item.findtext("title") or "").strip(),
            location_raw="; ".join(p for p in places if p) or None,
            description_html=item.findtext("description"),
            workplace={"fully": "remote", "hybrid": "hybrid", "none": "onsite"}.get(status),
            department=item.findtext("tt:department", None, ns),
            published_at=parse_date(item.findtext("pubDate")),
        ))
    # 100 items per page at most, so a full page means there may be another one.
    more: list[tuple[str, str]] = []
    if len(channel.findall("item")) >= 100:
        m = re.search(r"offset=(\d+)", ctx.url)
        offset = int(m.group(1)) if m else 0
        base = ctx.url.split("?")[0]
        more = [(f"{base}?per_page=100&offset={offset + 100}", "feed")]
    return ParseResult(jobs, next_urls=more, company_name=channel.findtext("title"))


def workable(body: bytes, ctx: ParseContext) -> ParseResult:
    data = _json(body)
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ParseError("no 'jobs' list")
    jobs = []
    for j in data["jobs"]:
        jobs.append(ParsedJob(
            external_id=j["shortcode"], url=j["url"], title=j["title"],
            location_raw=_join(j.get("city"), j.get("state"), j.get("country")),
            description_html=j.get("description"),
            workplace="remote" if j.get("telecommuting") else None,
            department=j.get("department"), employment_type=j.get("employment_type"),
            published_at=parse_date(j.get("published_on") or j.get("created_at")),
        ))
    return ParseResult(jobs, company_name=data.get("name"))
