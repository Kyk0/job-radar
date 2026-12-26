"""Where each platform lives, and which parser reads it."""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import quote

from ..config import ROOT
from . import platforms
from .base import Parser


@dataclass(frozen=True)
class Platform:
    kind: str
    feed_url: str          # {t} = company token
    host_key: str          # one rate limit for the whole platform
    parser: Parser
    version: str = "1"

    def url(self, token: str) -> str:
        if self.kind == "personio":  # token "acme.de" lives at acme.jobs.personio.de
            name, _, tld = token.rpartition(".")
            if tld not in ("de", "com") or not name:
                raise ValueError(f"bad personio token {token!r}")
            token = f"{name}.jobs.personio.{tld}"
        return self.feed_url.format(t=quote(token, safe=".-_~"))


PLATFORMS = {p.kind: p for p in [
    Platform("greenhouse", "https://boards-api.greenhouse.io/v1/boards/{t}/jobs?content=true",
             "greenhouse.io", platforms.greenhouse),
    Platform("lever", "https://api.lever.co/v0/postings/{t}?mode=json", "lever.co",
             platforms.lever),
    Platform("lever_eu", "https://api.eu.lever.co/v0/postings/{t}?mode=json", "eu.lever.co",
             platforms.lever),
    Platform("ashby", "https://api.ashbyhq.com/posting-api/job-board/{t}?includeCompensation=true",
             "ashbyhq.com", platforms.ashby),
    Platform("recruitee", "https://{t}.recruitee.com/api/offers/", "recruitee.com",
             platforms.recruitee),
    Platform("personio", "https://{t}/xml", "personio.com", platforms.personio),
    Platform("teamtailor", "https://{t}.teamtailor.com/jobs.rss?per_page=100&offset=0", "teamtailor.com",
             platforms.teamtailor),
    Platform("workable", "https://apply.workable.com/api/v1/widget/accounts/{t}?details=true",
             "workable.com", platforms.workable),
]}

SITES = ROOT / "src" / "jobradar" / "parsers" / "sites"


@lru_cache(maxsize=2000)
def get_parser(name: str) -> tuple[Parser, str]:
    """Return (parser, version). 'site:<name>' loads a parser written by the parser agent."""
    if name in PLATFORMS:
        return PLATFORMS[name].parser, PLATFORMS[name].version
    if name.startswith("site:"):
        path = SITES / f"{name[5:]}.py"
        spec = importlib.util.spec_from_file_location(f"jobradar_site_{name[5:]}", path)
        if spec is None or spec.loader is None:
            raise KeyError(name)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.parse, str(getattr(module, "VERSION", "1"))
    if name.startswith("archive_"):
        from ..archive import html_parsers

        return html_parsers.PARSERS[name], html_parsers.VERSION
    if name == "jsonld":
        from . import jsonld

        return jsonld.parse, jsonld.VERSION
    raise KeyError(name)
