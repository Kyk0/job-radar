"""Raw responses on disk: zstd files named by the SHA-256 of the body.

The name is the content hash, so saving the same body twice costs nothing and a crash can never
leave a half written file under a valid name (write to a temp file, then rename).
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

import zstandard

from .config import VAR, settings

RAW = VAR / "raw"


class DiskFull(RuntimeError):
    """Raised when the shared disk is close to full; the run must stop, not retry."""


def raw_path(sha: str) -> Path:
    return RAW / sha[:2] / sha[2:4] / f"{sha}.zst"


def check_disk() -> None:
    free = shutil.disk_usage(RAW if RAW.exists() else VAR).free / 1e9
    if free < settings.disk_min_free_gb:
        raise DiskFull(f"only {free:.1f} GB free, limit is {settings.disk_min_free_gb}")


def save(body: bytes) -> str:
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
