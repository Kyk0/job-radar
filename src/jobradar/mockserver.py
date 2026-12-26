"""A local web server with made-up job boards, for tests and the load test only.

Every answer depends only on the URL and the seed, so the expected database content is known
exactly. It speaks just enough HTTP/1.1 for a real client and binds to 127.0.0.1 only.

  /b/<company>/<page>      a board page in the Greenhouse feed format
  /always/<status>         always this status
  /retry-after/<seconds>   429 with Retry-After the first time, then 200
  /drip                    one byte per second, never ends
  /robots.txt              forbids /private/
  /stats                   what was asked for, as JSON
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
import zlib
from collections import Counter
from dataclasses import dataclass

WORDS = (
    "build maintain data services team customers platform reliable product design review support "
    "release quality measure improve plan customer report research safety field office process "
    "python postgresql docker kubernetes sales finance logistics warehouse medical teaching energy "
    "network storage pipeline search mobile payments security audit training budget forecast"
).split()
CITIES = ["Vilnius, Lithuania", "Riga, Latvia", "Tallinn, Estonia", "Berlin, Germany",
          "Austin, TX", "Remote, Poland", "Kaunas, Lithuania", "London, UK"]
ROLES = ["Data Engineer", "Account Manager", "Nurse", "Backend Developer", "Warehouse Operator",
         "Product Designer", "Financial Analyst", "Support Specialist"]
FAULTS = ("429", "500", "slow", "broken")


@dataclass(frozen=True)
class MockConfig:
    seed: int = 1
    jobs_per_page: int = 1
    words: int = 250
    latency: float = 0.0           # seconds before each answer
    slow: float = 2.0              # seconds before a "slow" answer
    retry_after: int = 1
    rate_429: float = 0.0          # share of URLs whose first answer is a 429, and so on
    rate_500: float = 0.0
    rate_slow: float = 0.0
    rate_broken: float = 0.0


def job_ids(company: int, page: int, per_page: int) -> list[int]:
    return [company * 10_000_000 + page * 100 + n for n in range(per_page)]


def board_page(cfg: MockConfig, company: int, page: int) -> bytes:
    jobs = []
    for job_id in job_ids(company, page, cfg.jobs_per_page):
        rnd = random.Random(f"{cfg.seed}:{job_id}")
        text = " ".join(rnd.choices(WORDS, k=cfg.words))
        jobs.append({
            "id": job_id, "title": f"{rnd.choice(ROLES)} {job_id}",
            "absolute_url": f"http://127.0.0.1/jobs/{job_id}",
            "location": {"name": rnd.choice(CITIES)}, "content": f"&lt;p&gt;{text}&lt;/p&gt;",
            "first_published": f"2026-{rnd.randint(1, 11):02d}-{rnd.randint(1, 28):02d}T08:00:00Z",
        })
    return json.dumps({"jobs": jobs, "meta": {"total": len(jobs)}}).encode()


def fault_of(cfg: MockConfig, path: str) -> str | None:
    """The fault of a URL is fixed by its hash. Only the first answer has it; a retry works."""
    x = zlib.crc32(f"{cfg.seed}:{path}".encode()) / 2**32
    for name, rate in zip(FAULTS, (cfg.rate_429, cfg.rate_500, cfg.rate_slow, cfg.rate_broken),
                          strict=True):
        if x < rate:
            return name
        x -= rate
    return None


class MockServer:
    def __init__(self, cfg: MockConfig | None = None) -> None:
        self.cfg = cfg or MockConfig()
        self.hits: Counter[str] = Counter()
        self.times: dict[str, list[float]] = {}   # company -> arrival times
        self.agents: set[str] = set()
        self.port = 0
        self._server: asyncio.Server | None = None

    async def start(self, port: int = 0) -> int:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", port, backlog=2048)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self.port

    async def stop(self) -> None:
        if self._server:
            self._server.close()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                path = head.split(b" ", 2)[1].decode()
                for line in head.split(b"\r\n"):
                    if line.lower().startswith(b"user-agent:"):
                        self.agents.add(line[11:].decode().strip())
                if not await self._answer(path, writer):
                    break
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()

    @staticmethod
    def _send(writer: asyncio.StreamWriter, status: int, body: bytes, extra: str = "",
              claim: int | None = None) -> None:
        writer.write(
            f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n{extra}"
            f"Content-Length: {len(body) if claim is None else claim}\r\n\r\n".encode() + body)

    async def _answer(self, path: str, w: asyncio.StreamWriter) -> bool:
        """Write one response. False means: close the connection."""
        self.hits[path] += 1
        first = self.hits[path] == 1
        parts = path.strip("/").split("/")
        if path == "/stats":
            self._send(w, 200, json.dumps({
                "requests": sum(self.hits.values()), "urls": len(self.hits),
                "max_hits": max(self.hits.values())}).encode())
        elif path == "/robots.txt":
            self._send(w, 200, b"User-agent: *\nDisallow: /private/\n")
        elif parts[0] == "always":
            self._send(w, int(parts[1]), b"{}")
        elif parts[0] == "retry-after" and first:
            self._send(w, 429, b"{}", f"Retry-After: {parts[1]}\r\n")
        elif parts[0] == "drip":
            w.write(b"HTTP/1.1 200 X\r\nContent-Length: 100000\r\n\r\n")
            while True:
                w.write(b"x")
                await w.drain()
                await asyncio.sleep(1)
        elif parts[0] == "b" and len(parts) == 3:
            self.times.setdefault(parts[1], []).append(time.monotonic())
            return await self._board(path, int(parts[1]), int(parts[2]), first, w)
        elif parts[0] == "retry-after":
            self._send(w, 200, board_page(self.cfg, 0, 0))
        else:
            self._send(w, 404, b"{}")
        await w.drain()
        return True

    async def _board(self, path: str, company: int, page: int, first: bool,
                     w: asyncio.StreamWriter) -> bool:
        cfg = self.cfg
        fault = fault_of(cfg, path) if first else None
        if cfg.latency or fault == "slow":
            await asyncio.sleep(cfg.slow if fault == "slow" else cfg.latency)
        if fault == "429":
            self._send(w, 429, b"{}", f"Retry-After: {cfg.retry_after}\r\n")
        elif fault == "500":
            self._send(w, 500, b"oops")
        elif fault == "broken":  # promises more bytes than it sends, then hangs up
            body = board_page(cfg, company, page)
            self._send(w, 200, body[: len(body) // 2], claim=len(body))
        else:
            self._send(w, 200, board_page(cfg, company, page))
        await w.drain()
        return fault != "broken"


async def _serve(cfg: MockConfig, port: int) -> None:
    server = MockServer(cfg)
    print(await server.start(port), flush=True)  # the caller reads the port from stdout
    await asyncio.Event().wait()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=0)
    for name, default in MockConfig.__dataclass_fields__.items():
        p.add_argument("--" + name.replace("_", "-"), type=type(default.default),
                       default=default.default)
    a = vars(p.parse_args())
    port = a.pop("port")
    asyncio.run(_serve(MockConfig(**a), port))


if __name__ == "__main__":
    main()
