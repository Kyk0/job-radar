"""Find company tokens on hiring platforms in the Common Crawl URL index.

Run with `python -m jobradar.discovery.candidates`. Two files are written under var/discovery/:

* candidates.csv    one row per (kind, token): input for live verification of the feeds.
* captures.csv.zst  one row per archived listing, feed or job page: input for the history loader.

Both are replaced atomically after every crawl from the second one on, so they can be used while the
run continues. A token is only a candidate: nothing here checks that the board is still alive.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

import zstandard

from jobradar.archive.ccindex import REPO_ROOT, Capture, CCIndex, HttpFetcher

log = logging.getLogger(__name__)

OUT_DIR = REPO_ROOT / "var" / "discovery"
CRAWLS = (
    *(f"CC-MAIN-2026-{w}" for w in "51 47 43 39 34 30 25 21 17 12 08 04".split()),
    "CC-MAIN-2025-51",
    "CC-MAIN-2025-47",
)
SURT_PREFIXES = (
    "co,lever,",
    "com,ashbyhq,",
    "com,personio,jobs,",
    "com,pinpointhq,",
    "com,recruitee,",
    "com,teamtailor,",
    "com,workable,apply)",
    "de,personio,jobs,",
    "hr,breezy,",
    "io,greenhouse,",
)
CANDIDATE_FIELDS = ("kind", "token", "sample_url", "crawls_seen", "last_seen_crawl")
CAPTURE_FIELDS = (
    "kind", "token", "page_type", "external_id", "url", "timestamp", "digest", "filename",
    "offset", "length", "crawl", "partial",
)  # fmt: skip

UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
LOCALE = r"(?:/[a-z]{2}(?:-[a-z]{2,4})?)?"
TOKEN_RE = re.compile(r"[\w][\w.&+'() -]{0,99}")
UUID_RE = re.compile(UUID, re.I)
ASSET_RE = re.compile(
    r"\.(?:txt|xml|json|js|css|map|ico|png|jpe?g|gif|svg|webp|woff2?|php|html?|md|rss|pdf)$", re.I
)
# First path segments and subdomains that belong to the platform, not to a company.
RESERVED_PATHS = frozenset(
    "api embed assets static js css images img fonts jobs job j search users login logout signin "
    "signup sign_in robots sitemap favicon null undefined none v0 v1 v2 v3 _next cdn-cgi "
    "privacy terms about healthcheck .well-known oauth oembed meeting b".split()
)
RESERVED_SUBDOMAINS = frozenset(
    "www app api apis docs doc developer developers help support status blog careers-page cdn "
    "assets static auth login mail email go info marketing learn academy trust partners partner "
    "tt demo staging sandbox test integrations marketplace hire community updates changelog "
    "attachments images img media get pages click links link track sso id my admin developer-docs "
    "feedback events resources".split()
)
# Documentation placeholders, and trial accounts whose jobs are made up.
NOT_A_COMPANY = re.compile(
    r"_|your[-_]?company|your_account_subdomain|leverdemo|.*-demo(?:\.[a-z]{2,3})?|sandbox.*-\w+", re.I
)
# Path tokens that differ only in case are the same board on these platforms, so keep one spelling.
# Lever is left alone: whether its tokens ignore case is not documented.
CASE_INSENSITIVE = frozenset(
    "greenhouse ashby recruitee personio teamtailor workable breezy pinpoint".split()
)
# Query parameters that only track visitors, choose a language or show a banner. Any other parameter
# on a listing may filter or paginate it, and such a page must not be read as the full job list.
HARMLESS_PARAM = re.compile(
    r"utm_.*|gh_.*|ref|referrer|source|src|s|error|not_found|lng|lang|language|locale|display|"
    r"content|embed|for|b|validityToken|mode|_pc|pid|it|fbclid|gclid|hsCtaAttrib|scroll_to|"
    r"includeCompensation|lever-.*|_x_tr_.*|_gl|_ga|trk|via|iis|iisn",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Page:
    """What a URL says about a job board. page_type is None if only the token is useful.

    partial marks a page that cannot be read as the full job list (filtered, paginated, a teaser) or
    that holds no job data at all.
    """

    kind: str
    token: str
    page_type: str | None = None
    external_id: str = ""
    partial: bool = False


@dataclass(frozen=True, slots=True)
class PathRule:
    """Maps a path (after the token, or the whole path on subdomain platforms) to a page type."""

    page_type: str
    pattern: re.Pattern[str]
    partial: bool = False


def _rule(page_type: str, pattern: str, partial: bool = False) -> PathRule:
    return PathRule(page_type, re.compile(pattern, re.I), partial)


# Application forms (/apply, /application, /c/new) are left out: they rarely hold the job text.
RULES: dict[str, tuple[PathRule, ...]] = {
    "greenhouse": (_rule("listing", r"/?"), _rule("detail", r"/jobs/(\d+)/?")),
    "greenhouse_api": (
        _rule("feed", r"(?:/(?:jobs|departments|offices))/?"),
        _rule("detail", r"/jobs/(\d+)/?"),
    ),
    "lever": (_rule("listing", r"/?"), _rule("detail", rf"/({UUID})/?")),
    "lever_api": (_rule("feed", r"/?"), _rule("detail", rf"/({UUID})/?")),
    "ashby": (_rule("listing", r"/?"), _rule("detail", rf"/({UUID})/?")),
    "ashby_api": (_rule("feed", r"/?"),),
    # The HTML pages are empty shells filled by JavaScript; only the .md versions hold job data.
    "workable": (
        _rule("listing", r"/?", partial=True),
        _rule("feed", r"/jobs\.md"),
        _rule("detail", r"/j/([0-9A-F]{10})/?", partial=True),
        _rule("detail", r"/jobs/view/([0-9A-F]{10})\.md"),
    ),
    "workable_api": (_rule("feed", r"(?:/jobs)?/?"),),
    "recruitee": (
        _rule("listing", rf"(?:/l)?{LOCALE}/?"),
        _rule("feed", r"/api/offers/?"),
        _rule("detail", rf"(?:/l)?{LOCALE}/o/([^/]+)/?"),
    ),
    "personio": (
        _rule("listing", r"/?"),
        _rule("feed", r"/(?:xml|search\.json)/?"),
        _rule("detail", r"/job/(\d+)/?"),
    ),
    "teamtailor": (
        _rule("listing", rf"{LOCALE}/jobs/?"),
        # The start page shows only a selection of jobs.
        _rule("listing", rf"{LOCALE}/?", partial=True),
        _rule("feed", rf"{LOCALE}/jobs\.(?:rss|json|md)"),
        _rule("detail", rf"{LOCALE}/jobs/(\d+)(?:-[^/]*)?"),
    ),
    "breezy": (
        _rule("listing", r"/?"),
        _rule("feed", r"/json/?"),
        _rule("detail", r"/p/([0-9a-f]{12,14})(?:-[^/]*)?/?"),
    ),
    "pinpoint": (
        _rule("listing", rf"{LOCALE}/?"),
        _rule("feed", rf"{LOCALE}/(?:postings|jobs)\.json"),
        _rule("detail", rf"{LOCALE}/(?:postings/({UUID})|jobs/(\d+))/?"),
    ),
}
API_PATHS: dict[str, tuple[str, re.Pattern[str]]] = {
    "boards-api.greenhouse.io": ("greenhouse", re.compile(r"/v1/boards/([^/]+)(.*)")),
    "api.greenhouse.io": ("greenhouse", re.compile(r"/v1/boards/([^/]+)(.*)")),
    "api.lever.co": ("lever", re.compile(r"/v0/postings/([^/]+)(.*)")),
    "api.eu.lever.co": ("lever_eu", re.compile(r"/v0/postings/([^/]+)(.*)")),
    "api.ashbyhq.com": ("ashby", re.compile(r"/posting-api/job-board/([^/]+)(.*)")),
}
WORKABLE_API = re.compile(r"/api/v\d/(?:widget/)?accounts/([^/]+)(.*)")
GREENHOUSE_BOARD = re.compile(r"(?:job-)?boards(?:\.[a-z]+)?\.greenhouse\.io")
GREENHOUSE_EMBED = re.compile(r"/embed/(job_board|job_app)(?:/js)?/?")
PATH_HOSTS = {
    "jobs.lever.co": "lever",
    "jobs.eu.lever.co": "lever_eu",
    "jobs.ashbyhq.com": "ashby",
    "apply.workable.com": "workable",
}
SUBDOMAIN_HOSTS = (
    (".jobs.personio.de", "personio", ".de"),
    (".jobs.personio.com", "personio", ".com"),
    (".recruitee.com", "recruitee", ""),
    (".teamtailor.com", "teamtailor", ""),
    (".breezy.hr", "breezy", ""),
    (".pinpointhq.com", "pinpoint", ""),
)


def clean_path_token(raw: str) -> str | None:
    """Decode and validate a token taken from a path or query; None if it cannot be a company."""
    token = unquote(raw).strip()
    if token.lower() in RESERVED_PATHS or ASSET_RE.search(token):
        return None
    if not TOKEN_RE.fullmatch(token) or UUID_RE.fullmatch(token) or NOT_A_COMPANY.fullmatch(token):
        return None
    return token


def clean_subdomain(raw: str) -> str | None:
    label = raw.lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*(?:\.[a-z]{2,3})?", label):
        return None
    if label.split(".")[0] in RESERVED_SUBDOMAINS or NOT_A_COMPANY.fullmatch(label):
        return None
    return label


def _is_filtered(query: str) -> bool:
    names = (name for name, _ in parse_qsl(query, keep_blank_values=True))
    return any(name and not HARMLESS_PARAM.fullmatch(name) for name in names)


def _classify(kind: str, rules: str, token: str, rest: str, query: str) -> Page:
    for rule in RULES[rules]:
        if match := rule.pattern.fullmatch(rest):
            if rule.page_type == "detail":
                external_id = next(group for group in match.groups() if group)
                return Page(kind, token, "detail", unquote(external_id), rule.partial)
            partial = rule.partial or _is_filtered(query)
            return Page(kind, token, rule.page_type, partial=partial)
    return Page(kind, token)


def _greenhouse_embed(match: re.Match[str], query: str) -> Page | None:
    params = dict(parse_qsl(query))
    token = clean_path_token(params.get("for", ""))
    if not token:
        return None
    if match[1] == "job_app":
        job = params.get("token", "")
        return Page("greenhouse", token, "detail" if job.isdigit() else None, job)
    if "/js" in match[0]:
        return Page("greenhouse", token)
    return Page("greenhouse", token, "listing", partial=_is_filtered(query))


def parse_url(url: str) -> Page | None:
    """Recognise the platform, company token and page type of a URL."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    path, query = parts.path, parts.query
    if host in API_PATHS:
        kind, pattern = API_PATHS[host]
        if (match := pattern.fullmatch(path)) and (token := clean_path_token(match[1])):
            return _classify(kind, f"{kind.removesuffix('_eu')}_api", token, match[2], query)
        return None
    for suffix, kind, tail in SUBDOMAIN_HOSTS:
        if host.endswith(suffix):
            label = clean_subdomain(host.removesuffix(suffix))
            return _classify(kind, kind, label + tail, path, query) if label else None
    if GREENHOUSE_BOARD.fullmatch(host):
        if match := GREENHOUSE_EMBED.fullmatch(path):
            return _greenhouse_embed(match, query)
        path_kind = "greenhouse"
    elif host in PATH_HOSTS:
        path_kind = PATH_HOSTS[host]
    else:
        return None
    if path_kind == "workable" and (match := WORKABLE_API.fullmatch(path)):
        if not (api_token := clean_path_token(match[1])):
            return None
        return _classify("workable", "workable_api", api_token, match[2], query)
    first, slash, rest = path.removeprefix("/").partition("/")
    path_token = clean_path_token(first)
    if not path_token:
        return None
    return _classify(path_kind, path_kind.removesuffix("_eu"), path_token, slash + rest, query)


@dataclass
class TokenStats:
    """Everything seen for one board, possibly under several spellings."""

    spellings: Counter[str] = field(default_factory=Counter)
    crawls: set[str] = field(default_factory=set)
    sample: tuple[int, str, str] = (-1, "", "")
    reachable: bool = False


PAGE_RANK = {None: 0, "detail": 1, "feed": 2, "listing": 3}


class Collector:
    """Accumulates tokens over crawls and picks the page rows for the history loader."""

    def __init__(self) -> None:
        self.tokens: dict[tuple[str, str], TokenStats] = defaultdict(TokenStats)

    def add(self, capture: Capture, page: Page) -> None:
        folded = page.token.casefold() if page.kind in CASE_INSENSITIVE else page.token
        stats = self.tokens[(page.kind, folded)]
        # 404 and 410 prove nothing about a company; redirects often mean a closed job on a live
        # board, or a board embedded in the company's own site.
        if capture.status in (404, 410):
            return
        stats.reachable = True
        stats.spellings[page.token] += 1
        stats.crawls.add(capture.crawl)
        rank = PAGE_RANK[page.page_type] if capture.status == 200 else -1
        stats.sample = max(stats.sample, (rank, capture.timestamp, capture.url))

    def rows(self) -> Iterator[dict[str, str | int]]:
        for (kind, _), stats in sorted(self.tokens.items()):
            if stats.reachable:
                yield {
                    "kind": kind,
                    "token": min(stats.spellings, key=lambda t: (-stats.spellings[t], t)),
                    "sample_url": stats.sample[2],
                    "crawls_seen": len(stats.crawls),
                    "last_seen_crawl": max(stats.crawls),
                }


def capture_row(capture: Capture, page: Page) -> dict[str, str | int]:
    return {
        "kind": page.kind,
        "token": page.token,
        "page_type": page.page_type or "",
        "external_id": page.external_id,
        "url": capture.url,
        "timestamp": capture.timestamp,
        "digest": capture.digest,
        "filename": capture.filename,
        "offset": capture.offset,
        "length": capture.length,
        "crawl": capture.crawl,
        "partial": int(page.partial),
    }


def write_csv(path: Path, fields: tuple[str, ...], rows: Iterable[dict[str, str | int]]) -> None:
    """Write CSV (zstd if the name ends in .zst) and rename it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as raw:
        if path.suffix == ".zst":
            with zstandard.ZstdCompressor(level=9).stream_writer(raw, closefd=False) as packed:
                _write_rows(packed, fields, rows)
        else:
            _write_rows(raw, fields, rows)
    tmp.replace(path)


def _write_rows(
    target: io.BufferedWriter | zstandard.ZstdCompressionWriter,
    fields: tuple[str, ...],
    rows: Iterable[dict[str, str | int]],
) -> None:
    text = io.TextIOWrapper(target, encoding="utf-8", newline="")  # type: ignore[type-var]
    writer = csv.DictWriter(text, fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    text.flush()
    text.detach()


def read_captures(path: Path) -> Iterator[dict[str, str]]:
    """Stream rows of a captures file."""
    with path.open("rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as packed:
        yield from csv.DictReader(io.TextIOWrapper(packed, encoding="utf-8", newline=""))


def scan_crawl(index: CCIndex, crawl: str, collector: Collector) -> Iterator[dict[str, str | int]]:
    """Feed one crawl to the collector and yield the rows worth loading later."""
    for prefix in SURT_PREFIXES:
        for capture in index.iter_captures(crawl, prefix):
            if not (page := parse_url(capture.url)):
                continue
            collector.add(capture, page)
            if capture.status == 200 and page.page_type:
                yield capture_row(capture, page)


def summarise(rows: Iterable[dict[str, str]]) -> dict[str, dict[str, dict[str, int]]]:
    """Per crawl and kind: number of captures of each type and of boards with a usable listing."""
    counts: dict[str, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    boards: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in rows:
        counts[row["crawl"]][row["kind"]][row["page_type"]] += 1
        if row["page_type"] != "detail" and row["partial"] == "0":
            boards[(row["crawl"], row["kind"])].add(row["token"].casefold())
    for (crawl, kind), tokens in boards.items():
        counts[crawl][kind]["boards_full_listing"] = len(tokens)
    return {c: {k: dict(v) for k, v in sorted(kinds.items())} for c, kinds in counts.items()}


def run(crawls: Iterable[str], out_dir: Path, index: CCIndex) -> None:
    collector = Collector()
    parts: list[Path] = []
    done: list[str] = []
    planned = list(crawls)
    for crawl in planned:
        part = out_dir / "parts" / f"{crawl}.csv.zst"
        write_csv(part, CAPTURE_FIELDS, scan_crawl(index, crawl, collector))
        parts.append(part)
        done.append(crawl)
        if len(done) < min(2, len(planned)):
            continue
        rows = list(collector.rows())
        write_csv(out_dir / "candidates.csv", CANDIDATE_FIELDS, rows)
        everything = (row for part in parts for row in read_captures(part))
        write_csv(out_dir / "captures.csv.zst", CAPTURE_FIELDS, everything)  # type: ignore[arg-type]
        log.info("%d crawls, %s", len(done), dict(Counter(str(row["kind"]) for row in rows)))
    summary = {
        "crawls": done,
        "malformed_index_lines": index.malformed,
        "tokens": dict(Counter(str(row["kind"]) for row in collector.rows())),
        "captures": summarise(row for part in parts for row in read_captures(part)),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crawls", nargs="*", default=CRAWLS)
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    fetcher = HttpFetcher()
    run(args.crawls, args.out, CCIndex(fetcher))
    log.info(
        "requests %d, failed attempts %d, %.0f MB",
        fetcher.requests, fetcher.failures, fetcher.bytes / 1e6,
    )  # fmt: skip


if __name__ == "__main__":
    main()
