"""Common Crawl index client and candidate discovery, on small local fixtures only."""

import gzip
import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from jobradar.archive.ccindex import (
    Block,
    Capture,
    CCIndex,
    HttpFetcher,
    IndexUnavailable,
    find_blocks,
    gunzip_members,
    merge_blocks,
    parse_line,
    retry_after_seconds,
)
from jobradar.discovery.candidates import (
    Collector,
    Page,
    parse_url,
    read_captures,
    run,
)

CRAWL = "CC-MAIN-2026-51"
JOB = "0ed21a00-e12a-4447-8de7-ff722a1b9a80"


def cdx_line(key: str, url: str, status: int = 200, timestamp: str = "20261210000000") -> bytes:
    payload = {
        "url": url, "mime": "text/html", "status": str(status), "digest": "D",
        "length": "10", "offset": "5", "filename": "w.warc.gz",
    }  # fmt: skip
    return f"{key} {timestamp} {json.dumps(payload)}\n".encode()


class FakeFetcher:
    """Serves a two-shard index from memory and records each request."""

    def __init__(self, blocks: list[tuple[str, list[bytes]]]) -> None:
        self.shards: dict[str, bytes] = {}
        self.calls: list[tuple[str, tuple[int, int] | None]] = []
        lines: list[str] = []
        for shard, content in blocks:
            data = gzip.compress(b"".join(content))
            offset = len(self.shards.get(shard, b""))
            self.shards[shard] = self.shards.get(shard, b"") + data
            first = b" ".join(content[0].split(b" ")[:2]).decode()
            lines.append(f"{first}\t{shard}\t{offset}\t{len(data)}\t{len(lines) + 1}")
        self.cluster = "\n".join(lines).encode()

    def get(self, path: str, byte_range: tuple[int, int] | None = None) -> bytes:
        self.calls.append((path, byte_range))
        if byte_range is None:
            return self.cluster
        return self.shards[path.rsplit("/", 1)[1]][slice(*byte_range)]


@pytest.fixture
def fetcher() -> FakeFetcher:
    board = "io,greenhouse,boards)"
    host = "https://boards.greenhouse.io"
    return FakeFetcher(
        [
            ("cdx-00000.gz", [cdx_line("com,a)/", "https://a.com/"),
                              cdx_line(f"{board}/acme", f"{host}/Acme")]),
            ("cdx-00000.gz", [cdx_line(f"{board}/acme/jobs/1", f"{host}/acme/jobs/1"),
                              cdx_line(f"{board}/acme/jobs/2", f"{host}/acme/jobs/2", 404)]),
            ("cdx-00001.gz", [cdx_line(f"{board}/beta", f"{host}/beta", 302),
                              cdx_line(f"{board}/gone", f"{host}/gone", 404),
                              cdx_line("io,zzz)/", "https://zzz.io/")]),
            ("cdx-00001.gz", [cdx_line("lt,cv)/", "https://cv.lt/")]),
        ]
    )  # fmt: skip


def test_iter_captures_includes_block_before_first_match(
    fetcher: FakeFetcher, tmp_path: Path
) -> None:
    found = list(CCIndex(fetcher, tmp_path).iter_captures(CRAWL, "io,greenhouse,"))
    assert [c.url.rsplit("greenhouse.io", 1)[1] for c in found] == [
        "/Acme", "/acme/jobs/1", "/acme/jobs/2", "/beta", "/gone",
    ]  # fmt: skip
    assert (found[0].offset, found[0].length, found[0].crawl) == (5, 10, CRAWL)


def test_cache_prevents_repeated_requests(fetcher: FakeFetcher, tmp_path: Path) -> None:
    first = list(CCIndex(fetcher, tmp_path).iter_captures(CRAWL, "io,greenhouse,"))
    # cluster.idx, then one range per shard because adjacent blocks are merged.
    assert len(fetcher.calls) == 3
    assert list(CCIndex(fetcher, tmp_path).iter_captures(CRAWL, "io,greenhouse,")) == first
    assert len(fetcher.calls) == 3


def test_find_blocks_when_nothing_matches() -> None:
    cluster = [b"com,a)/ 1\tcdx-0\t0\t5\t1", b"com,z)/ 1\tcdx-0\t5\t5\t2"]
    # The prefix could still be inside the first block, so exactly that one has to be read.
    assert find_blocks(cluster, "com,m)") == [Block("cdx-0", 0, 5)]


def test_merge_blocks_respects_shard_gap_and_size() -> None:
    blocks = [Block("a", 0, 5), Block("a", 5, 5), Block("a", 20, 5), Block("b", 25, 5)]
    assert merge_blocks(blocks) == [Block("a", 0, 10), Block("a", 20, 5), Block("b", 25, 5)]
    assert merge_blocks(blocks[:2], max_bytes=9) == blocks[:2]


def test_truncated_gzip_is_an_error() -> None:
    with pytest.raises(ValueError):
        list(gunzip_members(gzip.compress(b"hello" * 100)[:-10]))


@pytest.mark.parametrize("line", [b"", b"key 2026", b"key 2026 {bad", b'key 2026 {"url": "x"}'])
def test_malformed_lines_are_skipped(line: bytes) -> None:
    assert parse_line(line, CRAWL) is None


def http_fetcher(
    handler: Callable[[httpx.Request], httpx.Response], sleeps: list[float]
) -> HttpFetcher:
    client = httpx.Client(base_url="http://test", transport=httpx.MockTransport(handler))
    return HttpFetcher(client, min_interval=0, attempts=3, sleep=sleeps.append)


def test_fetcher_retries_and_honours_retry_after() -> None:
    busy = httpx.Response(503, headers={"Retry-After": "42"})
    replies = [busy, httpx.Response(206, content=b"ab")]
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Range"])
        return replies.pop(0)

    sleeps: list[float] = []
    fetcher = http_fetcher(handler, sleeps)
    assert fetcher.get("/x", (10, 12)) == b"ab"
    assert seen == ["bytes=10-11"] * 2
    assert 42.0 in sleeps
    assert (fetcher.requests, fetcher.failures) == (2, 1)


def test_fetcher_gives_up() -> None:
    sleeps: list[float] = []
    with pytest.raises(IndexUnavailable, match="3 attempts"):
        http_fetcher(lambda _: httpx.Response(403), sleeps).get("/x")
    fetcher = http_fetcher(lambda _: httpx.Response(404), sleeps)
    with pytest.raises(IndexUnavailable, match="404"):
        fetcher.get("/x")
    assert fetcher.requests == 1


def test_retry_after_formats() -> None:
    assert retry_after_seconds("7", 0) == 7
    assert retry_after_seconds("Thu, 01 Jan 1970 00:01:00 GMT", 20) == 40
    assert retry_after_seconds("soon", 0) is None
    assert retry_after_seconds(None, 0) is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://boards.greenhouse.io/acme", Page("greenhouse", "acme", "listing")),
        ("https://job-boards.eu.greenhouse.io/acme?error=true",
         Page("greenhouse", "acme", "listing")),
        ("https://job-boards.greenhouse.io/acme?departments%5B%5D=4",
         Page("greenhouse", "acme", "listing", partial=True)),
        ("https://job-boards.greenhouse.io/acme/jobs/123?gh_src=x",
         Page("greenhouse", "acme", "detail", "123")),
        ("https://boards.greenhouse.io/embed/job_board?for=acme&b=https%3A%2F%2Facme.com",
         Page("greenhouse", "acme", "listing")),
        ("https://boards.greenhouse.io/embed/job_app?for=acme&token=99",
         Page("greenhouse", "acme", "detail", "99")),
        ("https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true",
         Page("greenhouse", "acme", "feed")),
        (f"https://jobs.lever.co/Acme/{JOB}", Page("lever", "Acme", "detail", JOB)),
        (f"https://jobs.eu.lever.co/acme/{JOB}/apply", Page("lever_eu", "acme")),
        ("https://api.lever.co/v0/postings/acme?mode=json", Page("lever", "acme", "feed")),
        ("https://jobs.ashbyhq.com/XMTP%20Labs", Page("ashby", "XMTP Labs", "listing")),
        ("https://jobs.ashbyhq.com/cal.com", Page("ashby", "cal.com", "listing")),
        ("https://api.ashbyhq.com/posting-api/job-board/acme?includeCompensation=true",
         Page("ashby", "acme", "feed")),
        ("https://acme.recruitee.com/l/en/o/data-engineer?lang=nl",
         Page("recruitee", "acme", "detail", "data-engineer")),
        ("https://acme.jobs.personio.de/?language=en", Page("personio", "acme.de", "listing")),
        ("https://acme.jobs.personio.com/job/55?display=de",
         Page("personio", "acme.com", "detail", "55")),
        ("https://acme.na.teamtailor.com/en-GB/jobs/77-cook",
         Page("teamtailor", "acme.na", "detail", "77")),
        ("https://acme.teamtailor.com/", Page("teamtailor", "acme", "listing", partial=True)),
        ("https://apply.workable.com/acme/j/F04C00786F/",
         Page("workable", "acme", "detail", "F04C00786F", partial=True)),
        ("https://apply.workable.com/acme/jobs/view/F04C00786F.md",
         Page("workable", "acme", "detail", "F04C00786F")),
        ("https://acme.breezy.hr/p/ae5c579d462a-teacher",
         Page("breezy", "acme", "detail", "ae5c579d462a")),
        (f"https://acme.pinpointhq.com/en/postings/{JOB}",
         Page("pinpoint", "acme", "detail", JOB)),
        ("https://acme.recruitee.com/robots.txt", Page("recruitee", "acme")),
        ("https://jobs.lever.co/robots.txt", None),
        ("https://apply.workable.com/j/FFF8FA3714", None),
        ("https://boards.greenhouse.io/embed/job_board/js", None),
        (f"https://jobs.ashbyhq.com/{JOB}/{JOB}", None),
        ("https://app.teamtailor.com/companies/x", None),
        ("https://acme-demo.na.teamtailor.com/jobs", None),
        ("https://boards.greenhouse.io/YOUR_COMPANY", None),
        ("https://greenhouse.io.evil.example/acme", None),
        ("https://[broken/acme", None),
    ],
)  # fmt: skip
def test_parse_url(url: str, expected: Page | None) -> None:
    assert parse_url(url) == expected


def capture(url: str, status: int = 200, crawl: str = CRAWL) -> Capture:
    return Capture("k", "20261210000000", url, status, "text/html", "D", "f", 0, 1, crawl)


def test_collector_merges_case_only_where_it_is_safe() -> None:
    collector = Collector()
    urls = ["https://jobs.ashbyhq.com/Ramp", "https://jobs.ashbyhq.com/ramp"] + [
        "https://jobs.ashbyhq.com/ramp?embed=js",
        "https://jobs.lever.co/Foo",
        "https://jobs.lever.co/foo",
    ]
    for url in urls:
        page = parse_url(url)
        assert page
        collector.add(capture(url), page)
    assert [(r["kind"], r["token"]) for r in collector.rows()] == [
        ("ashby", "ramp"), ("lever", "Foo"), ("lever", "foo"),
    ]  # fmt: skip


def test_run_writes_candidates_and_captures(fetcher: FakeFetcher, tmp_path: Path) -> None:
    run([CRAWL], tmp_path / "out", CCIndex(fetcher, tmp_path / "cache"))
    lines = (tmp_path / "out" / "candidates.csv").read_text().splitlines()
    # "gone" was only ever a 404; the redirecting "beta" stays a candidate.
    assert [line.split(",")[1] for line in lines[1:]] == ["Acme", "beta"]
    rows = list(read_captures(tmp_path / "out" / "captures.csv.zst"))
    assert [(r["page_type"], r["external_id"]) for r in rows] == [("listing", ""), ("detail", "1")]
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert summary["captures"][CRAWL]["greenhouse"]["boards_full_listing"] == 1
