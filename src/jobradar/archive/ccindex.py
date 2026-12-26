"""Client for the Common Crawl URL index, read straight from its static files.

The public CDX server is slow and often overloaded. The index behind it is a set of sorted "ZipNum"
files: `cluster.idx` names the first key of every gzip block, and `cdx-000NN.gz` holds the blocks.
One download of `cluster.idx` per crawl (about 110 MB, stored compressed) plus a few HTTP range
requests therefore replaces thousands of CDX server queries. Everything fetched is cached on disk.
"""

from __future__ import annotations

import bisect
import email.utils
import json
import logging
import os
import time
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx
import psycopg
import zstandard

log = logging.getLogger(__name__)

BASE_URL = "https://data.commoncrawl.org"
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CACHE = REPO_ROOT / "var" / "ccindex"
MAX_RANGE_BYTES = 16 * 1024 * 1024
# Common Crawl answers 403 as well as 503 when a client should slow down.
RETRY_STATUSES = frozenset({403, 429, 500, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class Capture:
    """One archived response; filename, offset and length locate its WARC record."""

    urlkey: str
    timestamp: str
    url: str
    status: int
    mime: str
    digest: str
    filename: str
    offset: int
    length: int
    crawl: str


@dataclass(frozen=True, slots=True)
class Block:
    """A gzip block inside one cdx shard."""

    shard: str
    offset: int
    length: int


class IndexUnavailable(RuntimeError):
    """The index file could not be fetched."""


class Fetcher(Protocol):
    def get(self, path: str, byte_range: tuple[int, int] | None = None) -> bytes: ...


def user_agent() -> str:
    """Project user agent; reads .env directly so this module does not need the database config."""
    if value := os.environ.get("JR_USER_AGENT"):
        return value
    env = REPO_ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "JR_USER_AGENT" and value.strip():
                return value.strip().strip("\"'")
    raise RuntimeError("JR_USER_AGENT is not set in the environment or .env")


def retry_after_seconds(header: str | None, now: float) -> float | None:
    """Parse Retry-After, which is either a number of seconds or an HTTP date."""
    if not header:
        return None
    if header.strip().isdigit():
        return float(header)
    try:
        return max(0.0, email.utils.parsedate_to_datetime(header).timestamp() - now)
    except ValueError:
        return None


def reserve_shared_slot() -> float:
    """Reserve the next slot for data.commoncrawl.org in host_state and return the seconds to wait.

    The archive loader uses the same row, so both together stay within one limit. Without a database
    (first setup, tests) only the local interval of the fetcher applies.
    """
    from jobradar.config import settings  # not needed to read cached index files

    query = """
        INSERT INTO host_state AS h (host_key, interval_s, next_slot)
        VALUES ('data.commoncrawl.org', 1.0, clock_timestamp() + interval '1 second')
        ON CONFLICT (host_key) DO UPDATE SET next_slot =
          greatest(h.next_slot, clock_timestamp(), coalesce(h.blocked_until, '-infinity'))
          + make_interval(secs => h.interval_s)
        RETURNING extract(epoch FROM
          next_slot - make_interval(secs => interval_s) - clock_timestamp())::float8
    """
    try:
        with psycopg.connect(settings.dsn, connect_timeout=5) as conn:
            row = conn.execute(query).fetchone()
    except psycopg.OperationalError:
        log.debug("no database, using the local request interval only")
        return 0.0
    return max(0.0, float(row[0])) if row else 0.0


class HttpFetcher:
    """Sequential GETs with a minimum interval between requests and exponential backoff."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        min_interval: float = 1.1,
        attempts: int = 7,
        sleep: Callable[[float], None] = time.sleep,
        reserve: Callable[[], float] | None = None,
    ) -> None:
        self._client = client or httpx.Client(
            base_url=BASE_URL,
            headers={"User-Agent": user_agent(), "Accept-Encoding": "identity"},
            timeout=httpx.Timeout(120, connect=20),
        )
        self._min_interval = min_interval
        self._attempts = attempts
        self._sleep = sleep
        # An injected client means a test: do not touch the shared limit then.
        self._reserve = reserve or (reserve_shared_slot if client is None else lambda: 0.0)
        self._last = float("-inf")
        self.requests = 0
        self.failures = 0
        self.bytes = 0

    def get(self, path: str, byte_range: tuple[int, int] | None = None) -> bytes:
        headers = {}
        if byte_range:
            headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1] - 1}"
        problem = ""
        for attempt in range(self._attempts):
            self._sleep(max(0.0, self._last + self._min_interval - time.monotonic()))
            self._sleep(self._reserve())
            self._last = time.monotonic()
            self.requests += 1
            wait: float | None = None
            try:
                response = self._client.get(path, headers=headers)
            except httpx.TransportError as exc:
                problem = type(exc).__name__
            else:
                expected = 206 if byte_range else 200
                size_ok = not byte_range or len(response.content) == byte_range[1] - byte_range[0]
                if response.status_code == expected and size_ok:
                    self.bytes += len(response.content)
                    return response.content
                problem = f"HTTP {response.status_code}, {len(response.content)} bytes"
                if response.status_code >= 400 and response.status_code not in RETRY_STATUSES:
                    self.failures += 1
                    raise IndexUnavailable(f"{path}: {problem}")
                wait = retry_after_seconds(response.headers.get("Retry-After"), time.time())
            self.failures += 1
            if attempt + 1 < self._attempts:
                pause = max(wait or 0.0, min(120.0, 3.0 * 2**attempt))
                log.warning("%s: %s, retry in %.0f s", path, problem, pause)
                self._sleep(pause)
        raise IndexUnavailable(f"{path}: {problem} after {self._attempts} attempts")


def write_atomic(path: Path, data: bytes) -> None:
    """Write through a temporary file so a killed run never leaves a truncated cache entry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def find_blocks(cluster: list[bytes], surt_prefix: str) -> list[Block]:
    """Blocks that may hold keys starting with the prefix.

    Each line only names the first key of its block, so matching keys can also sit at the end of
    the block just before the first matching line.
    """
    prefix = surt_prefix.encode()
    start = max(0, bisect.bisect_left(cluster, prefix) - 1)
    end = bisect.bisect_left(cluster, prefix + b"\xff")
    blocks = []
    for line in cluster[start:end]:
        _, shard, offset, length, *_ = line.split(b"\t")
        blocks.append(Block(shard.decode(), int(offset), int(length)))
    return blocks


def merge_blocks(blocks: list[Block], max_bytes: int = MAX_RANGE_BYTES) -> list[Block]:
    """Join adjacent blocks so that one range request covers many of them."""
    merged: list[Block] = []
    for block in blocks:
        last = merged[-1] if merged else None
        if (
            last
            and last.shard == block.shard
            and last.offset + last.length == block.offset
            and last.length + block.length <= max_bytes
        ):
            merged[-1] = Block(last.shard, last.offset, last.length + block.length)
        else:
            merged.append(block)
    return merged


def gunzip_members(data: bytes) -> Iterator[bytes]:
    """Decompress concatenated gzip members one at a time."""
    while data:
        member = zlib.decompressobj(wbits=31)
        yield member.decompress(data) + member.flush()
        if not member.eof:
            raise ValueError("truncated gzip member")
        data = member.unused_data


def parse_line(line: bytes, crawl: str) -> Capture | None:
    """Parse `urlkey timestamp {json}`; returns None for a malformed line."""
    try:
        key, timestamp, payload = line.decode("utf-8", "replace").split(" ", 2)
        data = json.loads(payload)
        return Capture(
            urlkey=key,
            timestamp=timestamp,
            url=data["url"],
            status=int(data["status"]),
            mime=data.get("mime-detected") or data.get("mime") or "",
            digest=data.get("digest", ""),
            filename=data["filename"],
            offset=int(data["offset"]),
            length=int(data["length"]),
            crawl=crawl,
        )
    except (ValueError, KeyError, TypeError):
        return None


class CCIndex:
    """Prefix queries over the URL index of any monthly crawl."""

    def __init__(self, fetcher: Fetcher | None = None, cache_dir: Path = DEFAULT_CACHE) -> None:
        self._fetcher = fetcher or HttpFetcher()
        self._cache = cache_dir
        self._cluster: tuple[str, list[bytes]] | None = None
        self.malformed = 0

    def iter_captures(self, crawl: str, surt_prefix: str) -> Iterator[Capture]:
        """Yield captures whose SURT key starts with the prefix, e.g. `io,greenhouse,boards)/`."""
        prefix = surt_prefix.encode()
        for block in merge_blocks(find_blocks(self._load_cluster(crawl), surt_prefix)):
            for member in gunzip_members(self._load_range(crawl, block)):
                for line in member.splitlines():
                    if not line.startswith(prefix):
                        continue
                    if capture := parse_line(line, crawl):
                        yield capture
                    else:
                        self.malformed += 1

    def _load_cluster(self, crawl: str) -> list[bytes]:
        # Only one crawl is kept in memory: the list takes a few hundred MB.
        if self._cluster and self._cluster[0] == crawl:
            return self._cluster[1]
        self._cluster = None
        path = self._cache / crawl / "cluster.idx.zst"
        if path.exists():
            raw = zstandard.ZstdDecompressor().decompress(path.read_bytes())
        else:
            raw = self._fetcher.get(f"/cc-index/collections/{crawl}/indexes/cluster.idx")
            write_atomic(path, zstandard.ZstdCompressor(level=6).compress(raw))
        lines = raw.splitlines()
        self._cluster = (crawl, lines)
        return lines

    def _load_range(self, crawl: str, block: Block) -> bytes:
        name = f"{block.shard.removesuffix('.gz')}-{block.offset}-{block.length}.gz"
        path = self._cache / crawl / name
        if path.exists():
            return path.read_bytes()
        data = self._fetcher.get(
            f"/cc-index/collections/{crawl}/indexes/{block.shard}",
            (block.offset, block.offset + block.length),
        )
        write_atomic(path, data)
        return data
