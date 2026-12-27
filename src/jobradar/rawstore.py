"""Raw responses on disk: zstd files named by the SHA-256 of the body.

The name is the content hash, so saving the same body twice costs nothing and a crash can never
leave a half written file under a valid name (write to a temp file, then rename).

Contact data is removed here, before the first byte is written, so no caller can store it by mistake.
The hash is that of the cleaned body. A body that is not text raises `NotText` and is not stored.
"""

from __future__ import annotations

import asyncio
import hashlib
import multiprocessing
import os
import shutil
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

import zstandard

from .config import VAR, settings
from .pii_body import NotText, clean_body

RAW = VAR / "raw"


class DiskFull(RuntimeError):
    """Raised when the shared disk is close to full; the run must stop, not retry."""


def raw_path(sha: str) -> Path:
    return RAW / sha[:2] / sha[2:4] / f"{sha}.zst"


def check_disk() -> None:
    free = shutil.disk_usage(RAW if RAW.exists() else VAR).free / 1e9
    if free < settings.disk_min_free_gb:
        raise DiskFull(f"only {free:.1f} GB free, limit is {settings.disk_min_free_gb}")


def _clean(body: bytes) -> bytes:
    """A body that the cleaning cannot read is refused like a picture: never store it unchecked, and
    never let one strange page stop a crawl."""
    try:
        return clean_body(body)
    except NotText:
        raise
    except Exception as e:  # noqa: BLE001
        raise NotText(f"cannot be cleaned: {type(e).__name__}") from e


def save(body: bytes) -> str:
    """Clean and store. Takes up to seconds of CPU for a large body: use save_async in a crawler."""
    return write_clean(_clean(body))


_pool: ProcessPoolExecutor | None = None
CLEAN_WORKERS = 6


def _cleaners() -> ProcessPoolExecutor:
    global _pool
    if _pool is None:
        # Not "fork": the crawler has threads and open connections, which a fork would copy.
        _pool = ProcessPoolExecutor(CLEAN_WORKERS, mp_context=multiprocessing.get_context("forkserver"))
    return _pool


async def save_async(body: bytes) -> str:
    """Like save, with the cleaning in another process, so the event loop never waits for it."""
    global _pool
    if len(body) < 2000:
        return await asyncio.to_thread(save, body)
    for last in (False, True):
        pool = _cleaners()
        try:
            clean = await asyncio.get_running_loop().run_in_executor(pool, _clean, body)
            break
        except BrokenProcessPool:
            if _pool is pool:
                _pool = None  # the next call starts new workers
            if last:
                raise
    return await asyncio.to_thread(write_clean, clean)


def write_clean(body: bytes) -> str:
    """Store a body that clean_body has already seen."""
    sha = hashlib.sha256(body).hexdigest()
    path = raw_path(sha)
    if path.exists():
        return sha
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{id(body)}.tmp")
    tmp.write_bytes(zstandard.ZstdCompressor(level=9).compress(body))
    os.replace(tmp, path)
    return sha


def load(sha: str) -> bytes:
    data = raw_path(sha).read_bytes()
    return zstandard.ZstdDecompressor().decompressobj().decompress(data)


__all__ = ["RAW", "DiskFull", "NotText", "check_disk", "load", "raw_path", "save", "save_async", "write_clean"]
