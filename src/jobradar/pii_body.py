"""Clean a whole response (HTML, JSON, RSS/XML) before it is written to disk.

The parsers must read the cleaned body exactly like the original, so nothing is re-serialised: the
original text is kept and only the found pieces are replaced, wherever they sit (between tags, in an
attribute, in a JSON string inside a script).
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable, Iterator
from functools import lru_cache
from html.entities import html5
from typing import Any

from . import pii
from .pii import EMAIL_MARK, NAME_MARK, PHONE_MARK, Span

VERSION = 10  # raise it when the rules change; scrub_old then visits every file again


class NotText(ValueError):
    """The body is an image, a PDF, an archive: we cannot check it, so it is not stored."""


_MAGIC = (b"%PDF", b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"PK\x03\x04", b"\x1f\x8b", b"RIFF", b"\xd0\xcf\x11\xe0",
          b"\x28\xb5\x2f\xfd", b"BZh", b"7z\xbc\xaf", b"OggS", b"ID3", b"wOF")


# ---- names shared by the pieces of one advert ----------------------------------------------------------

class Doc:
    """Text pieces of one advert. A name found in one piece is removed from all of them."""

    def __init__(self, page: bool = False) -> None:
        self.names: set[str] = set()
        self.first_alone = not page

    def spans(self, text: str) -> list[Span]:
        found = _find(text, self.first_alone)
        self.names |= pii.names_in(text, found)
        return list(found)

    def more(self, text: str) -> list[Span]:
        return pii.spread(text, frozenset(self.names), self.first_alone)


@lru_cache(maxsize=2000)
def _find(text: str, first_alone: bool) -> tuple[Span, ...]:
    """Cached: many feeds hold one text two or three times, and companies repeat their boilerplate."""
    return tuple(pii.find(text, first_alone))


# ---- HTML -------------------------------------------------------------------------------------------------

_BREAK = frozenset("p div li ul ol br h1 h2 h3 h4 h5 h6 tr section td th dt dd dl article header footer nav aside main table "
                   "button option figure figcaption address blockquote hr form label title body head".split())
# As in browsers, a quote opens a value only after "=". With <a rel=""index"> any other rule takes half the page for one tag.
_INSIDE = r"(?:=\s*+\"[^\"]*+\"|=\s*+'[^']*+'|[^>])*+"
_PIECE = re.compile(
    r"<!--.*?-->|<!\[CDATA\[|\]\]>"
    r"|<(?P<raw>script|style)\b(?P<rawattr>" + _INSIDE + r")>(?P<code>.*?)</(?P=raw)\s*>"
    r"|</?(?P<tag>[a-zA-Z][\w:-]*)" + _INSIDE + r">|</?[a-zA-Z!?][^>]*>"
    r"|&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[a-zA-Z][a-zA-Z0-9]{1,31});?",
    re.S | re.I)
_ATTR = re.compile(r"(?P<name>[^\s\"'<>/=]+)(?P<eq>\s*=\s*)(?:\"(?P<dq>[^\"]*)\"|'(?P<sq>[^']*)'|(?P<un>[^\s\"'>]+))")
_CONTACT_HREF = re.compile(r"\s*(?:https?://)?(?:#?mail(?:to)?|tel\.?|fax|sms|callto|whatsapp|skype|viber|tg|facetime)(?::|%3a)|\s*\+\d[\d\s()/.-]{6,}$|\s*javascript:.{0,40}mail"
                           r"|.*/cdn-cgi/l/email-protection", re.I)
_URL_ATTR = frozenset("href src srcset action data-src data-srcset data-href poster cite formaction data-url".split())
_TEXT_ATTR = frozenset("alt title aria-label placeholder content value summary data-title data-name data-author".split())
_TAG_HINT = re.compile(r"@|%40|mail(?:to)?:|tel:|sms:|callto|whatsapp|skype|wa\.me|cfemail|email-protection|linkedin\.com|xing\.com|calendly|"
                       r"\bt\.me/|&#|%40|\{|\[|alt=|title=|label=|content=|\d{3}", re.I)
_PORTRAIT = re.compile(r"(?:(?:portrait|porträt|foto|photo|bild|picture|headshot|profile|image|avatar)\W+(?:of|von|van|de|af|av)?\s*)?", re.I)


_PERSON_HREF = re.compile(r"href\s*=\s*[\"']?\s*(?:mailto:[^\"'?\s]|tel:|https?://(?:[\w-]+\.)?(?:linkedin\.com/(?:in|pub)/|xing\.com/profile/))", re.I)
_LINK_HINT = f" {pii.LINK_MARK} "


def _entity(raw: str) -> str:
    """The text of an entity, or the entity itself if browsers would show it as it is."""
    if raw[1] == "#" or raw.endswith(";") or raw[1:] in html5:
        return html.unescape(raw)
    return raw


def _new_word(before: str, after: str) -> bool:
    return (before.islower() and after.isupper()) or (before.isalnum() and after == "+") or (
        before.isalpha() and after.isdigit()) or (before.isdigit() and after.isalpha())


class _View:
    """The visible text of an HTML piece, with the source position of every character."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.parts: list[tuple[int, int, int, bool]] = []  # text position, source start, source end, is entity
        self.tags: list[tuple[int, int, str]] = []         # source start, source end, kind
        self.titles: list[tuple[int, int]] = []            # text ranges of links and main headings
        texts: list[str] = []
        size = at = 0
        opened: dict[str, int] = {}

        def text(value: str, a: int, b: int, entity: bool) -> None:
            nonlocal size
            if value:
                self.parts.append((size, a, b, entity))
                texts.append(value)
                size += len(value)

        def gap() -> None:
            nonlocal size
            texts.append("\n")
            size += 1

        for m in _PIECE.finditer(source):
            text(source[at:m.start()], at, m.start(), False)
            at = m.end()
            if m["raw"]:
                self.tags.append((m.start(), m.end(), "code"))
                gap()
            elif m["tag"]:
                self.tags.append((m.start(), m.end(), "tag"))
                name = m["tag"].lower()
                if name in ("a", "h1", "title"):
                    if m[0][1] != "/":
                        opened[name] = size
                    elif name in opened:
                        self.titles.append((opened.pop(name), size))
                if name == "a" and _PERSON_HREF.search(m[0]):
                    # The link text may be only "Write to me": the name beside it is still a contact.
                    texts.append(_LINK_HINT)
                    size += len(_LINK_HINT)
                if name in _BREAK:
                    gap()
                elif texts and _new_word(texts[-1][-1:], "+" if source.startswith(("&#043;", "&#43;", "&plus;"), at) else source[at:at + 1]):
                    gap()  # <span>Berlin</span><span>Full time</span> are two words
            elif m[0][0] == "&":
                text(_entity(m[0]), m.start(), m.end(), True)
            elif m[0].startswith("<!--"):
                self.tags.append((m.start(), m.end(), "comment"))
        text(source[at:], at, len(source), False)
        self.text = "".join(texts).replace("\xa0", " ").replace("\u200b", " ").replace("\u00ad", " ")
        self.size = size

    def in_title(self, s: Span) -> bool:
        """A name inside a longer link or heading is part of a job title: 'Joan Doe Fellowship 2027'."""
        for a, b in self.titles:
            if a <= s.start and s.end <= b:
                rest = self.text[a:s.start] + " " + self.text[s.end:b]
                return len(re.findall(r"[^\W\d_]{3,}", rest)) >= 2 and not pii.before_role(self.text, s.end)
        return False

    def edits(self, spans: list[Span]) -> Iterator[tuple[int, int, str]]:
        """Source ranges to replace. Tags inside a removed piece stay where they are."""
        i = 0
        for s in pii.tidy(spans):
            while i < len(self.parts) and self._end(i) <= s.start:
                i += 1
            mark, k = s.mark, i
            while k < len(self.parts) and self.parts[k][0] < s.end:
                pos, a, b, entity = self.parts[k]
                if entity:
                    yield a, b, mark
                else:
                    yield a + max(0, s.start - pos), a + min(b - a, s.end - pos), mark
                mark = ""
                k += 1

    def _end(self, i: int) -> int:
        pos, a, b, entity = self.parts[i]
        return pos + (len(_entity(self.source[a:b])) if entity else b - a)


def _apply(source: str, edits: list[tuple[int, int, str]]) -> str:
    out, at = [], 0
    for a, b, new in sorted(edits):
        if a < at:
            continue
        out += [source[at:a], new]
        at = b
    return "".join([*out, source[at:]])


def _name_slug(names: frozenset[str]) -> re.Pattern[str] | None:
    """jane-doe, jane_doe, Jane%20Doe: file names of portraits."""
    full = [n.split(" ") for n in names if " " in n]
    if not full:
        return None
    return re.compile("|".join(r"(?:[-_ .+]|%20)?".join(re.escape(w) for w in n) for n in sorted(full)), re.I)


# Not logo@2x.png and not the package lodash@4.17.min.js
# Bounded: a font inside a style sheet is one word of a million letters.
_URL_MAIL = re.compile(r"[\w.+-]{1,64}+(?:@|%40)(?!\d[\w-]*\.)[\w\u2010\u2011-]+(?:\.[\w-]+)*\.(?!(?:png|jpe?g|gif|svg|webp|avif|css|m?js|html?|ico|pdf)\b)"
                       r"[a-z]{2,}(?![\w@-])", re.I)


def _clean_url(url: str, slug: re.Pattern[str] | None) -> str:
    if _CONTACT_HREF.match(html.unescape(url)[:300]):
        # The subject of a mail link often names the job and its place, and some parsers read it.
        subject = re.search(r"[?&;](subject=[^&]*)", url, re.I) if re.match(r"\s*mailto", url, re.I) else None
        return "mailto:?" + _clean_url(subject[1], slug) if subject else ""
    if pii.PERSON_LINK.match(url.strip()):
        return ""
    if "@" in url or "%40" in url.lower():
        url = _URL_MAIL.sub("removed", url)
    if "+" in url:
        url = re.sub(r"(?<=[:/ ])\+\d{8,15}(?!\d)", "removed", url)
    return slug.sub("removed", url) if slug else url


def clean_url(url: str) -> str:
    """A web address that is kept in a log, without the addresses of people."""
    return _URL_MAIL.sub("removed", url)


def _is_person(value: str) -> bool:
    """A short text that is nothing but a first name and a surname."""
    m = pii.CANDIDATE.fullmatch(value, _PORTRAIT.match(value).end())  # type: ignore[union-attr]
    if not m or not 2 <= len(m[0].split()) <= 4:
        return False
    words = m[0].split()
    return pii._is_first(words[0])[1] and pii._surname_ok(words[-1], True) and m[0].casefold() not in pii._known_names()


_CONTACT_SCHEME = re.compile(r"\s*(?:https?://)?(?:mailto|tel|fax|sms|callto):", re.I)
MARKS = re.compile(r"\[(?:email|phone|link|name) removed\]")


_SCHEME_LEFT = re.compile(r"((?:mailto|tel|fax|sms):)(?=[^\"'\\<>\s?&]*[\d@])[^\"'\\<>\s?&]+", re.I)


def _clean_tag(tag: str, doc: Doc) -> str:
    names = frozenset(doc.names)
    if not names and not _TAG_HINT.search(tag):
        return tag
    slug = _name_slug(names)

    def fix(m: re.Match[str]) -> str:
        name = m["name"].lower()
        group = "dq" if m["dq"] is not None else "sq" if m["sq"] is not None else "un"
        raw = m[group]
        if not raw:
            return m[0]
        new = raw
        if name in _URL_ATTR:
            new = _clean_url(raw, slug if name != "href" else None)
        elif "cfemail" in name:
            new = ""
        elif _CONTACT_SCHEME.match(raw) and MARKS.search(raw) is None:
            new = _clean_url(raw, None) if name != "title" else ""
        elif name in ("class", "id", "style", "d", "datetime", "integrity", "nonce") or name.endswith("id"):
            if "@" not in raw and not (name == "data-trackid" and "+" in raw):
                return m[0]
            new = _URL_MAIL.sub("removed", raw) if "@" in raw else pii.replace(raw, pii.strict_spans(raw))
        elif name.startswith(("on", "@", "x-on")):  # location.href='tel:...'
            new = _js_text(raw, doc)
        else:
            value = html.unescape(raw)
            changed = value
            if value[:1] in "{[" and len(value) > 10:
                changed = clean_json(value, doc) or pii.scrub_short(value)
            elif re.match(r"https?://\S+$", value):
                changed = _clean_url(value, slug)
            elif name in _TEXT_ATTR or name.startswith("data-") or "@" in value:
                if "<" in value and ">" in value:
                    changed = clean_html(value, doc)
                elif name in ("alt", "title", "aria-label") and _is_person(value.strip()):
                    changed = NAME_MARK
                elif len(value) > 80 or "@" in value:
                    changed = pii.replace(value, [*doc.spans(value), *doc.more(value)])
                elif not re.fullmatch(r"[\d.,:-]+", value) or value[0] == "0":
                    changed = pii.replace(value, [*pii.strict_spans(value), *doc.more(value)])
            if changed != value:
                new = html.escape(changed, quote=True)
        if new == raw:
            return m[0]
        q = {"dq": '"', "sq": "'", "un": '"'}[group]
        return f"{m['name']}{m['eq']}{q}{new}{q}"

    head = re.match(r"</?[\w:!?-]+", tag)
    cut = head.end() if head else 0
    done = tag[:cut] + _ATTR.sub(fix, tag[cut:])
    # Escaped quotes, as in <a href=\\"tel:030...\\"> inside a broken JSON body, hide the start of the value.
    return _SCHEME_LEFT.sub(r"\1", done) if ":" in done else done


def clean_html(source: str, doc: Doc | None = None) -> str:
    """Text between tags, attributes, scripts and comments of an HTML page or fragment."""
    doc = doc or Doc()
    view = _View(source)
    spans = doc.spans(view.text)
    spans += doc.more(view.text)  # names known from other pieces
    if not doc.first_alone:  # a whole page
        spans = [s for s in spans if s.mark != NAME_MARK or not view.in_title(s)]
    edits = list(view.edits(spans))
    for a, b, kind in view.tags:
        old = source[a:b]
        if kind == "tag":
            new = _clean_tag(old, doc)
        elif kind == "comment":
            new = "<!--" + clean_html(old[4:-3], doc) + "-->" if len(old) > 12 else old  # often adverts of last month
        else:
            m = _PIECE.match(old)
            if not m:
                continue
            start = m.start("code")
            if m["raw"].lower() == "style":  # comments name the author of the theme
                new = _URL_MAIL.sub("removed", old) if "@" in old else old
            else:
                new = _clean_tag(old[:start], doc) + _clean_code(old[start:m.end("code")], doc) + old[m.end("code"):]
        if new != old:
            edits.append((a, b, new))
    return _apply(source, edits) if edits else source


# ---- scripts --------------------------------------------------------------------------------------------

_ASSIGN = re.compile(r"(?:[\w$\])]\s*=|\(|,)\s*(?=[{\[]\s*[\"{\[])")
_JS_CONTACT = re.compile(
    r"(\\*[\"'])((?:[\w-]*(?:e-?mail(?:address)?|phone(?:number)?|telephone|mobile)|tel|fax|whatsapp|recruiter(?:name)?|contactname|"
    r"contactperson|hiringmanager|firstname|lastname)\1\s*:\s*)(?:(\\*[\"'])(?!\3)(.{1,200}?)\3|\+?\d{6,15}\b)", re.I | re.S)
# In code a backslash belongs to the next character: "\\njane@..." starts at the j, and a link ends before \\".
_JS_MAIL = re.compile(r"(?:(?<![\w.+\\-])|(?<=\\[nrt])|(?<=\\u[0-9a-fA-F]{4}))[\w.+-]+(?:@|\\u0040|%40|\\x40)[\w\u2010\u2011-]+(?:\.[\w-]+)*\.[a-zA-Z]{2,}(?![\w/-])")


_JS_LINK = re.compile(
    r"(?:https?:(?:\\*/){2})?(?:[\w-]+\.)?(?:linkedin\.com\\*/(?:mwlite\\*/)?(?:in|pub)\\*/|xing\.com\\*/(?:profile|people)\\*/|"
    r"calendly\.com\\*/|wa\.me\\*/)(?:[^\s<>\"'`()\[\]\\]|\\+/)*", re.I)
_JS_ENTITY_MAIL = re.compile(r"(?:&#x?\w{2,5};|[\w.+-]){1,60}(?:&#64;|&#x40;)(?:&#x?\w{2,5};|[\w.-]){4,}", re.I)
_JS_NBSP_PHONE = re.compile(r"\+\d[\d ()/-]*(?:(?:\\+u0026nbsp;|&nbsp;|\\+u00a0)[\d ()/-]*\d)+")
_JS_ESCAPE = re.compile(r"\\+(?:[nrt]|u(?!0022|0027|005[cC])[0-9a-fA-F]{4})")


def _clean_code(code: str, doc: Doc) -> str:
    body = code.strip()
    if body.startswith("<!--"):
        body = body[4:].removesuffix("-->").strip()
    if not body:
        return code
    if body[0] in "{[":
        done = clean_json(body, doc)
        if done is not None:
            return code.replace(body, done, 1) if done != body else code
    # Data assigned to a variable or passed to a function.
    out, at = [], 0
    decoder = json.JSONDecoder(object_pairs_hook=_Pairs, strict=False)
    for m in _ASSIGN.finditer(code):
        if m.end() < at:
            continue
        try:
            data, end = decoder.raw_decode(code, m.end())
        except (ValueError, RecursionError):
            continue
        if end - m.end() < 30:
            continue
        out += [_js_text(code[at:m.end()], doc), _rewrite(code[m.end():end], data, doc)]
        at = end
    out.append(_js_text(code[at:], doc))
    return "".join(out)


# Some sites keep whole adverts in strings of a script: __NUXT__=(function(a){return {text:"\\u003Cp..."}}), push([1,"4:[..."]).
_JS_STRING = re.compile(r'"(?:[^"\\\n]++|\\.)*+"|\'(?:[^\'\\\n]++|\\.)*+\'')
_JS_CODE = re.compile(r"\b(?:function|return|var|const|let|typeof)\b\s*[\w({\[]|=>|===|&&|\|\||[;{]\s*[\w-]+\s*:\s*[\w#-]+\s*;")
_MARKUP = re.compile(r"</?[a-zA-Z][^<>]*>")
_FLIGHT = re.compile(r"(?m)^[0-9a-f]*:(?=[\[{\"]|T[0-9a-f]+,|I\[|HL)")


def _js_string(m: re.Match[str], doc: Doc) -> str:
    """One string of a script. Everything that is not clearly text stays as it is."""
    old = m[0]
    if len(old) < 14 or old.count(" ") < 2:
        return old
    raw = old[1:-1]
    if old[0] == "'":
        raw = re.sub(r'(?<!\\)((?:\\\\)*)"', r'\1\\"', raw)
    raw = re.sub(r"(\\\\)|\\x([0-9a-fA-F]{2})|\\(')", lambda e: e[1] or (f"\\u00{e[2]}" if e[2] else e[3]), raw)
    try:
        text = json.loads(f'"{raw}"', strict=False)
    except ValueError:
        return old
    new = _js_value(text, doc)
    if new == text:
        return old
    out = _encode(new, old)
    if "<" in out and re.search(r"</(?:script|!--)", out, re.I):
        out = out.replace("</", "<\\/")
    return out if old[0] == '"' else "'" + out[1:-1].replace('\\"', '"').replace("'", "\\'") + "'"


def _js_value(text: str, doc: Doc) -> str:
    if _is_drawing(text):
        return text
    start = text.lstrip()[:1]
    if start in ("{", "[") and (done := clean_json(text, doc)) is not None:
        return done
    if _FLIGHT.search(text):  # rows of React: 4:["$","p",null,{"children":"Tel: ..."}]
        return "\n".join(_flight_row(row, doc) for row in text.split("\n"))
    if _MARKUP.search(text):
        return clean_html(text, doc)
    if _JS_CODE.search(text) or re.search(r'\w":|\\"', text):
        return _js_text(text, doc) if '"' in text else text  # a part of a row, or of JSON
    if len(text) < 80 or text.count(" ") < 8:
        return pii.replace(text, [*pii.strict_spans(text), *doc.more(text)])
    spans = doc.spans(text)
    return pii.replace(text, [*spans, *doc.more(text)])


def _flight_row(row: str, doc: Doc) -> str:
    m = _FLIGHT.match(row)
    head, rest = (row[:m.end()], row[m.end():]) if m else ("", row)
    if rest[:1] in ("{", "[") and (done := clean_json(rest, doc)) is not None:
        return head + done
    if _MARKUP.search(rest) and '":' not in rest:
        return head + clean_html(rest, doc)
    return head + _js_text(rest, doc)


def _js_text(code: str, doc: Doc) -> str:
    """Code that is not plain JSON, for example JSON inside a JavaScript string."""
    if len(code) < 8:
        return code
    code = _JS_STRING.sub(lambda m: _js_string(m, doc), code)

    def value(m: re.Match[str]) -> str:
        key, text = m[2].lower(), m[4]
        if text is None:
            return f"{m[1]}{m[2]}null"
        if "mail" in key and not re.search(r"@|\\u0040|%40", text):
            return m[0]
        if re.search(r"phone|tel|mobile|fax", key) and sum(c.isdigit() for c in text) < 6:
            return m[0]
        if not re.search(r"mail|phone|tel|mobile|fax", key) and not re.match(pii._UP, text):
            return m[0]
        return f"{m[1]}{m[2]}{m[3]}{m[3]}"

    code = _JS_CONTACT.sub(value, code)
    code = re.sub(r"((?:mailto|tel):)[^\"'`\\<> ?]+", r"\1", code)
    if "&#64;" in code or "&#x40;" in code.lower():
        code = _JS_ENTITY_MAIL.sub(EMAIL_MARK, code)
    if "nbsp" in code or "00a0" in code:
        code = _JS_NBSP_PHONE.sub(lambda m: PHONE_MARK if 8 <= len(re.sub(r"&nbsp;|\\\\u\w{4}|\D", "", m[0])) <= 15 else m[0], code)
    code = _JS_LINK.sub("", _JS_MAIL.sub(EMAIL_MARK, code))
    view = _JS_ESCAPE.sub(lambda m: " " * len(m[0]), code)  # same positions, but "\\nJane" is a word of its own
    spans = [Span(m.start(), m.end(), PHONE_MARK) for m in pii.INTL.finditer(view)
             if (view[m.start()] in "+(" or re.search(r"[ /]", m[0])) and pii._is_phone(view, m.start(), m.end(), 8, 15)]
    return pii.replace(code, [*spans, *doc.more(view)])


# ---- JSON -------------------------------------------------------------------------------------------------

class _Pairs(list[tuple[str, Any]]):
    """A JSON object as its pairs in order, so that the n-th string of the text is the n-th string here."""


_LITERAL = re.compile(r'"(?:[^"\\]++|\\.)*+"', re.S)
_KEY_MAIL = re.compile(r"(?:.*e?mail(?:s|address)?|mail(?:to|box)?)$")
_KEY_PHONE = re.compile(r"(?:.*(?:phone|telephone|mobile|whatsapp|telefon\w*|fax)(?:s|number|nr|no)?|tel|gsm|handy|cell)$")
_KEY_PERSON = re.compile(
    r"(?:(?:primary|main|hr|job|your|the)?(?:recruiter|recruitingcontact|hiringmanager|contactperson|contactname|contactpoint|"
    r"applicationcontact|contactinfo\w*|contactdetails|ansprechpartner\w*|ansprechperson\w*|kontaktperson\w*|kontakt|sourcer|"
    r"coordinator|jobowner|postedby|contacts?|consultant|talentpartner|hrbp|hrmanager|reportsto)s?(?:fullname|name|user)?|"
    r"firstname|lastname|givenname|familyname|surname|fullname|vorname|nachname|authorname|displayname)$")
_KEY_TITLE = re.compile(r"(?:title|name|headline|text|label|jobtitle|position|department|team|location|city|region|state|country|"
                        r"street\w*|address\w*|office|category|slug|company\w*|keywords?)$")
_KEY_TEXT = re.compile(r"desc|text|content|body|plain|note|additional|opening|summary|value|about|html|intro")
_KEY_SKIP = re.compile(r"(?:.*(?:id|uuid|guid|date|time|at|code|hash|token|key|version|currency|color|type|locale|lang\w*|shortcode|"
                       r"postalcode|zip|latitude|longitude|lat|lng|interval|unit))$")
_KEY_URL = re.compile(r"(?:.*(?:url|link|href|src|uri|path|image|logo|guid|sameas))$")
_ROLE_LABEL = re.compile(r"\b(?:recruiter|sourcer|hiring manager|contact|coordinator|hrbp|talent partner|posting owner|"
                         r"ansprech\w+|kontakt\w*|contactpersoon|interviewer|reports? to|vestigingsmanager|manager name)\b", re.I)


def _norm_key(key: str) -> str:
    return re.sub(r"[^a-z]", "", key.lower())


def _strings(node: Any, key: str = "", person: bool = False, group: int = 0,
             seen: list[int] | None = None) -> Iterator[tuple[str, str, bool, int]]:
    """Every string in document order: (text, key, belongs to a person, number of the advert).
    Keys are yielded too, with the key '\\0', because they are strings of the text as well."""
    seen = seen if seen is not None else [0]
    if isinstance(node, _Pairs):
        plain = {_norm_key(k): v for k, v in node}
        own = person or ("userid" in plain and "email" in plain) or plain.get("type") == "Person" or (
            "firstname" in plain and "lastname" in plain)
        label = next((v for k, v in node if _norm_key(k) in ("name", "label", "title", "key") and isinstance(v, str)), "")
        role = 0 < len(label) < 40 and ("value" in plain or "values" in plain) and bool(_ROLE_LABEL.search(label))
        for k, v in node:
            yield k, "\0", False, group
            n = _norm_key(k)
            mine = own or bool(_KEY_PERSON.match(n)) or (role and n in ("value", "values", "translations"))
            if role and person is False and n in ("name", "label", "title", "key"):
                mine = False
            yield from _strings(v, n, mine, group, seen)
    elif isinstance(node, list):
        for item in node:
            g = group
            if group == 0 and isinstance(item, _Pairs):
                seen[0] += 1
                g = seen[0]
            yield from _strings(item, key, person, g, seen)
    elif isinstance(node, str):
        yield node, key, person, group


def _is_enum(text: str) -> bool:
    return bool(re.fullmatch(r"[a-z_]+|[A-Z_]{2,}|https?://\S*|\d{1,5}|true|false|", text))


def _is_drawing(text: str) -> bool:
    """The path of an icon, "M30 0C22.04 0 14.41 3.01...", or another row of numbers without a word."""
    return len(text) > 24 and not re.search(r"[^\W\d_]{3}", text) and sum(c.isdigit() for c in text) > 14 and "@" not in text


def _new_string(text: str, key: str, person: bool, doc: Doc) -> Callable[[], str]:
    """Look at the string now, build the clean version later, when all names of the advert are known."""
    def same() -> str:
        return text

    if key == "\0":
        return (lambda: _URL_MAIL.sub("removed", text)) if "@" in text else same
    if len(text) < 3 or _is_drawing(text):
        return same
    if person and key not in ("type", "contacttype", "id", "context") and not _is_enum(text):
        if pii.CANDIDATE.fullmatch(text.strip()) and " " in text.strip() and pii._is_first(text.split()[0])[0]:
            doc.names.add(" ".join(text.split()))
        return lambda: ""
    if _KEY_MAIL.match(key) and "@" in text and len(text) < 200:
        return lambda: ""
    if _KEY_PHONE.match(key) and len(text) < 60 and sum(c.isdigit() for c in text) >= 6 and "://" not in text:
        return lambda: ""
    if key in ("mailboxemail",):
        return lambda: ""
    if re.match(r"(?:https?:)?//\S+$|(?:mailto|tel):", text):
        return lambda: _clean_url(text, None if _KEY_URL.match(key) and "image" not in key else _name_slug(frozenset(doc.names)))
    if text[0] in "{[" and text[-1] in "}]" and len(text) > 20:
        inner = clean_json(text, doc)
        if inner is not None:
            return lambda: inner
    markup = "<" in text and ">" in text
    escaped = not markup and "&lt;" in text
    if escaped:
        plain = html.unescape(text)
        cleaner = _html_later(plain, doc)
        return lambda: text if (new := cleaner()) == plain else html.escape(new, quote=True)
    if markup:
        return _html_later(text, doc)
    if _KEY_SKIP.match(key) and len(text) < 60 and "@" not in text and text[0] != "+":  # {"ID": "+65 6123 4567"} is a country
        return same
    if text[0] == "+" and "&nbsp;" in text and len(text) < 60:
        return lambda: PHONE_MARK if _JS_NBSP_PHONE.fullmatch(text) else text
    if len(text) < 80 and not _KEY_TITLE.match(key) and " " in text.strip() and (pii.strict_spans(text) or pii.MARK.search(text)):
        near = doc.spans(text)  # "Kontakt: Jane Doe, Tel: ..." as one short string of a page
        return lambda: pii.replace(text, [*near, *doc.more(text)])
    if len(text) < 80 or (_KEY_TITLE.match(key) and len(text) < 300):
        return lambda: pii.replace(text, [*pii.strict_spans(text), *(doc.more(text) if _KEY_TEXT.search(key) and key != "text" else [])])
    if "&" in text:  # plain text with entities
        return _html_later(text, doc)
    spans = doc.spans(text)
    return lambda: pii.replace(text, [*spans, *doc.more(text)])


def _html_later(text: str, doc: Doc) -> Callable[[], str]:
    doc.spans(_View(text).text)  # learns the names; clean_html finds the cached answer again
    return lambda: clean_html(text, doc)


def _encode(new: str, old: str) -> str:
    """A JSON string written in the style of the old one, so that it can stay inside a script."""
    out = json.dumps(new, ensure_ascii=old.isascii())
    if re.search(r"\\u003c", old, re.I) or "\\u0026" in old:
        out = out.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    elif "<\\/" in old or "\\/" in old:
        out = out.replace("/", "\\/")
    return out


_NOT_PERSON_KEY = re.compile(r"\0|.*(?:title|company|organi[sz]ation|location|city|region|street|address|department|team|category|office|url)")


_BEFORE_BAR = re.compile(r"\s+[|\u2013]\s+")


def _person_beside_contact(strings: list[tuple[str, str, bool, int]], later: list[Callable[[], str] | None],
                           docs: dict[int, Doc]) -> None:
    """A value that is only a full name, next to a value that is only an email or a phone number."""
    values = [(i, t, k, g) for i, (t, k, _, g) in enumerate(strings) if k != "\0" and t]
    contact = {n for n, (_, t, _, _) in enumerate(values)
               if MARKS.fullmatch(t.strip()) or len(t) < 60 and any(c in t for c in "@0123456789") and any(
                   s.end - s.start >= 0.7 * len(t.strip()) for s in pii.strict_spans(t))}
    for n in contact:
        for i, t, k, g in values[max(0, n - 3):n + 3]:
            name = _BEFORE_BAR.split(t.strip())[0]  # "Jane Doe | HR Business Partner"
            if len(t) < 80 and len(name) < 50 and not _NOT_PERSON_KEY.match(k) and _is_person(name):
                docs[g].names.add(" ".join(name.split()))
                later[i] = lambda: ""


def _rewrite(source: str, data: Any, parent: Doc | None) -> str:
    docs: dict[int, Doc] = {0: Doc()}
    if parent is not None:
        docs[0].names |= parent.names
    later: list[Callable[[], str] | None] = []
    texts: list[str] = []
    source_strings = list(_strings(data))
    for text, key, person, group in source_strings:
        texts.append(text)
        if len(text) < 3 or (key == "\0" and "@" not in text):
            later.append(None)
            continue
        doc = docs.setdefault(group, Doc())
        later.append(_new_string(text, key, person, doc))
    _person_beside_contact(source_strings, later, docs)
    if parent is not None:
        for d in docs.values():
            parent.names |= d.names
    i = -1

    def fix(m: re.Match[str]) -> str:
        nonlocal i
        i += 1
        build = later[i] if i < len(later) else None
        if build is None:
            return m[0]
        new = build()
        return m[0] if new == texts[i] else _encode(new, m[0])

    out = _LITERAL.sub(fix, source)
    if i + 1 != len(later):
        raise ValueError(f"{i + 1} strings in the text, {len(later)} in the data")
    return re.sub(r'("(?:\w*phone\w*|mobile|tel|fax)"\s*:\s*)\+?\d{6,15}(?=\s*[,}])', r"\1null", out, flags=re.I)


def clean_json(source: str, doc: Doc | None = None) -> str | None:
    """None if the text is not JSON."""
    try:
        data = json.loads(source, object_pairs_hook=_Pairs, strict=False)
    except (ValueError, RecursionError):
        return None
    return _rewrite(source, data, doc)


# ---- XML ---------------------------------------------------------------------------------------------------

_LEAF = re.compile(r"<(?P<tag>[\w:.-]+)(?P<attr>\s[^<>]*)?>(?:(?P<a>\s*<!\[CDATA\[)(?P<cdata>.*?)(?P<b>\]\]>\s*)|(?P<text>[^<]+))</(?P=tag)>", re.S)
_ITEM = re.compile(r"<(item|position|job|entry|offer|vacancy)\b[^>]*>.*?</\1>", re.S)


def clean_xml(source: str) -> str:
    out, at = [], 0
    for m in _ITEM.finditer(source):
        out += [_clean_leaves(source[at:m.start()]), _clean_leaves(m[0])]
        at = m.end()
    out.append(_clean_leaves(source[at:]))
    return "".join(out)


def _clean_leaves(source: str) -> str:
    doc, later = Doc(), []
    for m in _LEAF.finditer(source):
        text = m["cdata"] if m["cdata"] is not None else html.unescape(m["text"])
        key = _norm_key(m["tag"].rsplit(":", 1)[-1])
        later.append((m, text, _new_string(text, key, bool(_KEY_PERSON.match(key)), doc)))
    edits = []
    for m, text, build in later:
        new = build()
        if new == text:
            continue
        if m["cdata"] is not None:
            edits.append((m.start("cdata"), m.end("cdata"), new.replace("]]>", "]]&gt;")))
        else:
            edits.append((m.start("text"), m.end("text"), html.escape(new, quote=False)))
    return _apply(source, edits) if edits else source


# ---- bodies ------------------------------------------------------------------------------------------------

def is_text(body: bytes) -> bool:
    head = body[:4096]
    if head.startswith(_MAGIC) or b"ftyp" in head[4:12]:
        return False
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return True
    return head.count(0) == 0 and sum(c < 9 or 13 < c < 32 and c != 27 for c in head) <= len(head) // 50


def _decode(body: bytes) -> tuple[str, str, str]:
    """(text, codec, error handler); encoding with the same two gives the same bytes back."""
    if body[:2] in (b"\xff\xfe", b"\xfe\xff"):
        codec = "utf-16-le" if body[:2] == b"\xff\xfe" else "utf-16-be"
        return body.decode(codec, "surrogatepass"), codec, "surrogatepass"
    try:
        return body.decode("utf-8"), "utf-8", "strict"
    except UnicodeDecodeError:
        pass
    m = re.search(rb"(?:charset|encoding)\s*=\s*[\"']?([\w-]+)", body[:4096])
    if m and m[1].lower() not in (b"utf-8", b"utf8"):
        try:
            text = body.decode(m[1].decode())
            if text.encode(m[1].decode()) == body:
                return text, m[1].decode(), "xmlcharrefreplace"
        except (LookupError, UnicodeError):
            pass
    return body.decode("utf-8", "surrogateescape"), "utf-8", "surrogateescape"


_NUM = r"[+(]?\d[\d\s()/.\u2010-\u2015-]{5,18}\d"
_LAST = tuple(re.compile(p, re.I) for p in (
    # href="https://Tell:06 - 12345678", {"href":"tel: 2722 123-456"}, "Tel: 094 1234567" in a script
    rf"(?P<a>\b(?:tell?(?:to)?|sms|callto|whatsapp|telefax|fax|telefon|phone|mobile|mobil)\.?(?::|%3a)\s{{0,2}}/{{0,2}}(?:%20)?)(?P<n>{_NUM})(?![\w%])",
    # {\\"mobileNumber\\":\\"02861 1234 567\\"}, telephone:"38 12 34 56"; never a number without quotes, that is an id
    rf"(?P<a>(?:phone|telephone|mobile|fax|tel)(?:_?(?:number|nr|display|short))?\\*[\"']?\s?:\s?\[?\\*[\"'])(?P<n>{_NUM})(?=\\*[\"'])",
    rf"(?P<a>(?:phone|tel)[\w-]{{0,20}}:?\\*[\"'][^<>]{{0,80}}>(?:\s{{0,9}}</\w{{1,9}}>)?\s{{0,40}})(?P<n>{_NUM})(?=\s{{0,40}}<)",
    r"(?P<a>\btitle=\\*[\"'])(?P<n>\+?\d[\d ()/-]{7,16}\d)(?=\\*[\"'])",
    r"(?P<a>)(?P<n>&#43;\d[\d ()/-]{6,18}\d)(?!\d)"))


# An address that runs on after the hash of a file name. A hash alone before the @ is the key of a logging service.
_GLUED_MAIL = re.compile(r"(?:(?<=%3D)|(?<![\w.+-]))(?![0-9a-f]+@)[0-9a-f]{40,}[\w.+-]+(?:@|%40)(?!\dx)[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}")


def _last_look(text: str) -> str:
    """Numbers that only the finished body shows, because a script or a tag cut their label off."""
    def fix(m: re.Match[str]) -> str:
        number = m["n"]
        if len(re.sub(r"\D", "", number.replace("&#43;", "+"))) < 7 or pii._DATE.search(number) or pii._TIME.search(number):
            return m[0]
        if re.fullmatch(r"[1-9]\d+", number) and m["a"][-1:] not in "\"'>":  # {phone:38127274}: a value of a script
            return m[0]
        return m["a"]
    for pattern in _LAST:
        text = pattern.sub(fix, text)
    return _GLUED_MAIL.sub("removed", text)


def clean_body(body: bytes) -> bytes:
    """The same body without contact data. Raises NotText for anything that is not text."""
    if not body.strip():
        return body
    if not is_text(body):
        raise NotText("not a text response")
    text, codec, errors = _decode(body)
    start = text[:3000].lstrip("\ufeff \t\r\n")
    out: str | None = None
    if start[:1] in ("{", "["):
        bom = text[: len(text) - len(text.lstrip("\ufeff"))]
        out = clean_json(text[len(bom):])
        out = None if out is None else bom + out
    elif re.match(r"<\?xml|<rss|<feed|<workzag", start, re.I) and "<html" not in start.lower():
        out = clean_xml(text)
    if out is None:
        out = clean_html(text, Doc(page=True))
    out = _last_look(out)
    return body if out == text else out.encode(codec, errors)


__all__ = ["VERSION", "Doc", "NotText", "clean_body", "clean_html", "clean_json", "clean_xml", "is_text"]
