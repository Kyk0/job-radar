"""Look for a company site's terms of use and search them for a ban on automated access.

One request per site at most. "Not found" and "nothing said" are recorded as such; they are not consent.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from ..text import fold, html_to_text
from .career_pages import Page, SiteClient, page_links, site_key

TERMS_LINK = re.compile(
    r"\b(terms(?: (?:of (?:use|service)|and conditions|& conditions))?|conditions of use|legal(?: notice)?|"
    r"naudojimo(?:si)? (?:taisykl\w+|salyg\w+)|svetaines (?:taisykl\w+|naudojim\w+)|lietosanas (?:noteikum\w+)|"
    r"(?:kasutus|uld)?tingimus\w*|nutzungsbedingungen|rechtliche hinweise|mentions legales|conditions d.utilisation|"
    r"aviso legal|note legali|gebruiksvoorwaarden|disclaimer|regulamin|podminky uziti|kayttoehdot|"
    r"anvandarvillkor|vilkar)\b")
AUTOMATED = re.compile(
    r"scrap(?:e|ing|er)|crawl|spider|web robot|\brobots?\b|automated (?:means|system|tool|access|quer)|data mining|"
    r"text[- ]and[- ]data|automati[sz]\w+ (?:abruf|zugriff|auslesen|priemon|lidzek|vahend)|systematic\w* (?:extract|retriev|copy)|"
    r"systematische\w* (?:auslesen|abruf)", re.I)
BAN = re.compile(
    r"not (?:be )?(?:allowed|permitted|use)|may not|must not|shall not|prohibit|forbidden|without (?:\w+ ){0,4}(?:consent|"
    r"permission)|draudziam|aizliegt|keelatud|untersagt|verboten|nicht gestattet|nicht erlaubt|interdit|prohibid|vietat|"
    r"verboden|zabron|forbjud|forbud", re.I)


def judge(text: str) -> dict[str, Any]:
    """Every mention of automated access, and whether a prohibition stands within 250 characters of it."""
    hits = []
    for m in AUTOMATED.finditer(text):
        around = text[max(0, m.start() - 250):m.end() + 250]
        hits.append({"word": m.group(0), "ban": bool(BAN.search(fold(around)) or BAN.search(around)),
                     "text": " ".join(around.split())[:500]})
    return {"mentions": len(hits), "ban": any(h["ban"] for h in hits), "hits": hits[:3]}


async def check_terms(client: SiteClient, page: Page) -> dict[str, Any]:
    own = site_key(urlsplit(page.final_url).hostname or "")
    for url, node in page_links(page.tree, page.final_url):
        text = fold(node.text(separator=" "))[:80]
        if len(text) > 60 or not TERMS_LINK.search(text) or site_key(urlsplit(url).hostname or "") != own:
            continue
        found = await client.get(url, "terms")
        if not found.ok or found.body[:4] == b"%PDF":
            return {"url": url, "result": "not readable", "ban": False}
        verdict = judge(html_to_text(found.body.decode("utf-8", "replace")))
        result = "ban" if verdict["ban"] else "mentioned, no ban" if verdict["mentions"] else "nothing said"
        return {"url": url, "result": result, **verdict}
    return {"url": None, "result": "no terms link found", "ban": False}
