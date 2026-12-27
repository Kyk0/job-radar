"""Find and remove contact data in plain text: emails, phone numbers, profile links and names.

How names are found
* Only near contact data. A "window" is the text around an email, a phone number, a label such as
  "Recruiter:" or "Ansprechpartner", or a self-introduction. Names elsewhere (founders, streets,
  products) stay, because removing every capitalised word pair would destroy the text.
* Inside a window three independent signals vote: a list of 37,000 first names, small spaCy models,
  and the position right after a label or right before contact data.
* A name found once is removed in the whole advert, and so is its first name standing alone.

Everything here works on spans of the original text, so `pii_body` can apply them to HTML and JSON.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

EMAIL_MARK, PHONE_MARK, NAME_MARK, LINK_MARK = (
    "[email removed]", "[phone removed]", "[name removed]", "[link removed]")
MARK = re.compile(r"\[(?:email|phone|name|link) removed\]")


class Span(NamedTuple):
    start: int
    end: int
    mark: str


# ---- vocabulary ------------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def vocabulary() -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
    """(first names, first names that are also words or cities, common words, very common words)."""
    import gender_guesser

    first: set[str] = set()
    path = Path(gender_guesser.__path__[0]) / "data" / "nam_dict.txt"
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and line[0] not in "#=":
            first.update(p.casefold() for p in re.split(r"[+ ]", line[3:29].strip()) if len(p) > 1)
    double: set[str] = set()
    common: set[str] = set()
    top: set[str] = set()
    words = (Path(__file__).parent / "data" / "common_words.txt").read_text(encoding="utf-8")
    for w in words.splitlines():
        if w.startswith("#"):
            continue
        if w.startswith("~!"):
            first.discard(w[2:])
            common.add(w[2:])
        elif w.startswith("~"):
            double.add(w[1:])
        else:
            common.add(w.lstrip("!"))
            if w.startswith("!"):
                top.add(w[1:])
    return frozenset(first), frozenset(double), frozenset(common), frozenset(top)


# ---- emails and links --------------------------------------------------------------------------------

# Some pages put invisible characters around the @, links write it as %40.
_AT = r"(?:[\u200b-\u200d\u2060-\u2064\ufeff\u00ad]*[@\uff20][\u200b-\u200d\u2060-\u2064\ufeff\u00ad]*|\s?[(\[{<]\s?(?:at|@|ät|a|arroba|æt|snabel-?a|kukac|zavináč)\s?[)\]}>]\s?)"
_DOT = r"(?:\.|\s?[(\[{]\s?(?:dot|punkt|punt|point|punto|\.)\s?[)\]}]\s?)"
EMAIL = re.compile(
    rf"[\w.+'’&%-]{{0,64}}[\w+]{_AT}[\w\u2010\u2011-]+(?:{_DOT}[\w\u2010\u2011-]+)*{_DOT}[^\W\d_]{{2,}}(?![\w@])"
    # "jane.doe at example dot com"
    r"|[\w.+-]{1,64} (?:at|AT) [\w-]+(?: (?:dot|DOT) [\w-]+)* (?:dot|DOT) [a-zA-Z]{2,}\b"
    # inside a link; https%3A%2F%2Fmedium.com%2F%40jane.doe is an account
    r"|(?<![\w.+-])(?!2F%40)[\w.+-]{1,64}%40[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?![\w@])"
    # an address with a space around the @; "from @example.com" names a domain, not a person
    r"|(?P<loose>[\w.+-]{1,64})\s?@\s?(?P<dom>[\w-]+(?:\s?\.\s?[\w-]+)*\.\s?[a-zA-Z]{2,})\b",
    re.I,
)
# "jane.doe@company": the ending was forgotten. Without a dot in the name it could also be Lambda@Edge or
# Life@Company, so then a word such as "mail" has to stand before it.
NO_ENDING = re.compile(
    r"(?<![\w.@/$%=+-])(?!com\.)[a-z][\w-]*(?:\.[a-z][\w-]*){1,2}@(?!window\b|document\b|[0-9a-f]{6,8}\b)[a-z][\w-]{2,}(?:[.,][a-z]{1,3}\b)?(?![\w@/-])"
    r"|(?:\b(?:e-?mail(?:adres\w*|-adresse)?|e-?post|mail|via)\b(?: (?:to|naar|an|till|til|at))?:?\s{0,2}|\[name removed\]\s?\(|chef\w*, )"
    r"(?P<short>[a-z][\w-]+@[a-z][\w-]{2,})(?![\w@/.-])", re.I)
# Links that lead to one person.
PERSON_LINK = re.compile(
    r"(?:https?://)?(?:[\w-]+\.)?(?:linkedin\.com/(?:mwlite/)?(?:in|pub)/|xing\.com/(?:profile|people)/|calendly\.com/|"
    r"wa\.me/|api\.whatsapp\.com/send|t\.me/|cal\.com/|meetings(?:-\w+)?\.hubspot\.com/|"
    r"facebook\.com/profile\.php|join\.skype\.com/invite/|bookings\.cloud\.microsoft/book/|outlook\.office(?:365)?\.com/(?:book|owa/calendar)/)[^\s<>\"'()\[\]\\]*",
    re.I,
)
HANDLE = re.compile(
    r"\b(?:telegram|whatsapp|skype|wechat|viber|signal|line id)\b[^\n@\w]{0,4}(?:id\W{1,2})?(@[\w.]{4,}|live:[\w.]+)", re.I)


def _emails(text: str) -> Iterable[Span]:
    if "@" in text or "\uff20" in text or "%40" in text or re.search(r"[(\[{<]\s?(?:at|ät|a|arroba|æt|snabel|kukac|zavin)|\b[dD](?:ot|OT)\b",
                                                     text, re.I):
        for m in EMAIL.finditer(text):
            if m["loose"] is not None and "@" + m["dom"] in m[0]:
                word = m["loose"].casefold()
                if m[0][len(m["loose"])] != "@" and (word in vocabulary()[2] or word in _SMALL):
                    continue
            yield Span(m.start(), m.end(), EMAIL_MARK)
        for m in NO_ENDING.finditer(text) if "@" in text else ():
            yield Span(*m.span("short" if m["short"] else 0), EMAIL_MARK)
        for m in HANDLE.finditer(text):
            yield Span(m.start(1), m.end(1), LINK_MARK)
    if "/" in text:
        for m in PERSON_LINK.finditer(text):
            yield Span(m.start(), m.end(), LINK_MARK)


_SMALL = frozenset("from by to at an via von an und and or of in on us de du den it is @ the over bei per à".split())

# ---- phones --------------------------------------------------------------------------------------------

_SEP = r"[\s().\-/\u2010-\u2015\u2212\u00b7\u2022|]"
_RUN = rf"\d(?:{_SEP}{{0,3}}\d)"
_NOT_BEFORE = r"(?<![\w/=&#%$€£+])(?<!\d[.,\-])(?<![\w.]-)"
_NOT_AFTER = r"(?![\w%]|-\w)"
# After a plus the number may run into the next word: "+370 5 1234567Send us your CV".
INTL = re.compile(rf"{_NOT_BEFORE}(?:(?:\+|\uff0b|\(\+)\s?{_RUN}{{7,15}}(?![\d%]|-\d)|00\s?(?=[1-9]){_RUN}{{7,15}}(?![\w%]|-\d))")
NANP = re.compile(r"(?<![\w/=.$€£+-])(?:\+?1[-.\s])?(?:\([2-9]\d{2}\)\s?|[2-9]\d{2}([-.\s\u2010-\u2015]))\d{3}[-.\s\u2010-\u2015]\d{4}(?![\w%-])")
ZERO = re.compile(rf"{_NOT_BEFORE}\(?0{_SEP}{{0,2}}[1-9](?:{_SEP}{{0,3}}\d){{6,11}}{_NOT_AFTER}")
PHONE_WORD = re.compile(
    r"(?<!\w)(?:tel|tél|telf|tlfn?|tfn|phone|telephone|téléphone|telefon\w*|teléfono|telefone|telephon\w*|télephone|"
    r"tel[eé]f|rufnummer|durchwahl|festnetz|puh|puheli[nm]\w*|gsm|(?:kontakt)?tālr\w*|contact no|mob|mobil\w*|móvil|cell\w*|cellulare|celular|handy\w*|"
    r"whats\s?app|viber|fax|telefax|call|llámanos|ring|bel|appelez|anruf\w*|telefoon\w*|komórk\w*|kom|тел\w*|моб\w*|"
    r"τηλ\w*|τηλέφωνο|στο|στον|καλέστε|direct|hotline|helpline|nummer\w*|numer|number|t|m|p|f|☎️?|📞|📱|✆|電話|전화|☏)(?!\w)[.:\s]*", re.I)
LABELLED = re.compile(
    PHONE_WORD.pattern + r"(?:\((?:\w+\s?){1,3}\)|(?:nr|no|nummer|number|numer|num[ue]r\w{1,3}|us|me|oss|mig|meg|uns|at|on|op|på|unter|under|is|"
    r"au|al|pod|numeriu|to|til|till|direkte|direkt|op|zu|unserer?|onze|:|[^\d\s\w])[.:\s]*){0,4}(?P<num>[+(]{0,2}" + _RUN + r"{5,14})(?![\w%]|-\w)", re.I)
# Digits that may be a phone number when they stand next to other contact data.
NEARBY = re.compile(rf"{_NOT_BEFORE}(?<!\d )\(?{_RUN}{{6,13}}{_NOT_AFTER}")
_DATE = re.compile(r"(?<!\d)(?:\d{1,2}[./\-\s]{1,2}\d{1,2}[./\-\s]{1,2}(?:19|20)\d\d|(?:19|20)\d\d[./\-]\d{1,2}[./\-]\d{1,2}"
                   r"|(?:0?[1-9]|1[0-2])[./](?:19|20)\d\d\s?[/\-\u2010-\u2015]\s?(?:0?[1-9]|1[0-2])[./](?:19|20)\d\d"
                   r"|(?:19|20)\d\d\s?[/\-\u2010-\u2015]\s?(?:19|20)\d\d)(?!\d)")
_TIME = re.compile(r"(?<!\d)[0-2]?\d[.:][0-5]\d\s?[-\u2010-\u2015/]+\s?[0-2]?\d[.:][0-5]\d(?!\d)")
_THOUSANDS = re.compile(r"\d{1,3}(?:[\s.]\d{3})+")
_NUMBER_LABEL = re.compile(
    r"(?:\b(?:ref|reference|referenz\w*|id|kennziffer|stellen\w*|job|req\w*|code|kvk|cvr|vat|uid|nip|krs|regon|ičo|ico|dič|"
    r"hrb|iban|bsn|siret|siren|rcs|abn|acn|ein|btw|mva|org|orgnr|oib|license|licence|registration|registered|enterprise|"
    r"company|konto(?:nr|nummer|nr\.)?|account|bic|rpps|finess|kodas|reg|cui|zip|plz|isbn|issn|doi|(?-i:ISO|DIN|EN)|nmls|eoe|"
    r"salary|gehalt|usd|eur|gbp|inr|chf|nok|sek|dkk|pln|huf|jpy)\b\W{0,3}(?:(?:nr|no|number|nummer|id|num|code)\b\W{0,3})?|[$€£#₹¥])\s*$", re.I)
_MONEY_AFTER = re.compile(r"\s?(?:[$€£₹¥%]|(?:usd|eur|euro|gbp|kr|nok|sek|dkk|pln|zł|kč|czk|huf|inr|ft|chf|brutto|gross|per(?!\s?(?:e-?)?mail)|p\.a)\b)", re.I)


# ZIP+4 "07901-2140", Brazilian "01333-010", "08102 | 39.94" with coordinates, "0022 - 9085500" of a cost centre
_POSTCODE = re.compile(r"(?:\d{5}-\d{3,4}|00\d\d - \d{7})$|\d{5}\s?\|")


def _is_phone(text: str, start: int, end: int, low: int, high: int) -> bool:
    raw = text[start:end]
    digits = re.sub(r"\D", "", raw)
    if not low <= len(digits) <= high:
        return False
    # No date, time or register number starts with a plus: "+49 30 2025-2000", "ID: +65 6123 4567" are phones.
    plus = raw[0] == "+" and len(digits) > 8
    if not plus and (_DATE.search(raw) or _TIME.search(raw)):
        return False
    if re.fullmatch(r"[0-2]\d[0-5]\d\s?[-\u2010-\u2015]\s?[0-2]\d[0-5]\d", raw.strip()):  # 0900-1730
        return False
    # 01.00.02.01.00.1 is an account code, also when only a part of it was matched
    if len(re.findall(r"\.00(?=\.)", raw)) >= 2 or re.match(r"\.\d", text[end:end + 2]) or re.search(r"\d\.$", text[max(0, start - 2):start]):
        return False
    if _POSTCODE.match(raw) or re.fullmatch(r"\s*\d{4} - \d{7}\s*", text):  # a whole field "0170 - 8200170" is a cost centre
        return False
    if (digits.endswith("00000") and not re.match(r"\+\d+[ /-]", raw)) or len(set(digits)) == 1:
        return False
    if _THOUSANDS.fullmatch(raw.strip()) and digits.endswith("000"):
        return False
    return (plus or not _NUMBER_LABEL.search(text[max(0, start - 30):start])) and not _MONEY_AFTER.match(text[end:end + 14])


# Spellings that the general patterns miss, each with the words or the shape that make it a phone number.
_ODD_PHONES = tuple(re.compile(p) for p in (
    r"(?:📞|📱|☎️?|\b[Pp]h ?#)\s{0,2}(?P<n>\+?\d(?:[ -]?\d){7,13})(?!\d)",
    r"(?:\bvia|\bop|\b[Bb]el|\b[Tt]el\.?:?)\s{1,3}(?P<n>0\d(?:[ -]?\d){8})(?=[^\W\d_])",  # "06-12345678of stuur een mail"
    r"[Ww]hats\s?[Aa]pp\b[^\w\n+]{1,6}(?P<n>0\d{2,4}[ /-]?\d{6,9})(?!\d)",
    r"\[phone removed\] ?/? ?(?P<n>\d{3} \d\d \d\d|\d{3} \d{4})(?=\s?(?:/|,|\||E?-?[Mm]ail|\[|$))",  # the second of two numbers
    r"(?<![\w-])(?P<n>[2-9]\d\d-(?:\d{7}|\d{3}-\d{5}))(?![\w-])",
    r"[α-ωά-ώ]\s?:\s?(?P<n>2\d{2,3}\s?-?\s?\d{6,7})(?!\d)",
    r"\b(?:[Rr]ing\w*|[Kk]ontakt\w*|[Tt]lf\.?|[Tt]a kontakt)\b[^.\n\d]{0,60}\spå\s(?P<n>\d\d(?: \d\d){3}|\d{3} \d\d ?\d{3}|[2-9]\d{7})(?![\w%])",
    r"\b(?:\w*leder|rådgiver|sjef|leiar|Per|Kari|[A-ZÆØÅ][a-zæøå]+ [A-ZÆØÅ][a-zæøå]+)(?: [\wæøå]+){0,2} (?P<n>[49]\d{7})(?![\w%])",
    r"\b(?:[Cc]ontacter|[Aa]ppel\w+|[Jj]oindre)[^.\n\d]{0,20} au (?P<n>\d{3}[ .-]\d{4}|\d{3}[ .-]\d{3}[ .-]\d{4})(?!\d)",
    r"\b(?:CV|[Ww]hat.{0,3}[Aa]pp|[Cc]el\w*|[Ll]lama\w*|[Cc]omun\w+|[Cc]ont[aá]ct\w*)\W{0,3}al?:?\s(?P<n>\d{10})(?!\d)",
    r"(?<![\d.,])(?P<n>[679]\d\d\.\d\d\.\d\d\.\d\d)(?![\d.])"))
# "[name removed] (414 12 336)", "Jane Doe: 930 12 71"
_AFTER_NAME = re.compile(
    r"[\s:,(|\u2010-\u2015-]{1,4}(?:(?:på|via|op|au|at|on|under|unter|tlf|tel|mob\w*)\.?:?\s){0,2}(?P<n>[+(]?\d(?:[\s./()-]{0,2}\d){6,14})(?![\w%]|-\w)")


def _phones_after_names(text: str, ends: Iterable[int]) -> list[Span]:
    found = [m for e in ends if (m := _AFTER_NAME.match(text, e))]
    return [Span(m.start("n"), m.end("n"), PHONE_MARK) for m in found
            if _is_phone(text, m.start("n"), m.end("n"), 7, 15) and not re.match(r"(?:19|20)\d\d(?!\d)", m["n"])]


def _phones(text: str) -> list[Span]:
    out: list[Span] = []
    for odd in _ODD_PHONES:
        out += [Span(m.start("n"), m.end("n"), PHONE_MARK) for m in odd.finditer(text)
                if _is_phone(text[m.start("n"):m.end("n") + 14], 0, m.end("n") - m.start("n"), 7, 15)]  # "Ph# 72..." is no code
    for m in INTL.finditer(text):
        if _is_phone(text, m.start(), m.end(), 8, 15):
            out.append(Span(m.start(), m.end(), PHONE_MARK))
    for m in NANP.finditer(text):
        if _is_phone(text, m.start(), m.end(), 10, 11):
            out.append(Span(m.start(), m.end(), PHONE_MARK))
    for m in ZERO.finditer(text):
        if _is_phone(text, m.start(), m.end(), 8, 13):
            out.append(Span(m.start(), m.end(), PHONE_MARK))
    for m in LABELLED.finditer(text):
        # One letter is a label only as "T:" or "M."; "m 12 345 678" is a length or an area.
        weak = re.match(r"\w\b(?![.:])", m[0]) or re.match(
            r"(?:number|nummer\w*|numer|direct|call|ring|bel|kom|cell\w*|mob\w*)\b", m[0], re.I)
        if _is_phone(text, m.start("num"), m.end("num"), 8 if weak else 6, 14):
            out.append(Span(m.start("num"), m.end("num"), PHONE_MARK))
    return out


def _phones_nearby(text: str, found: Sequence[Span]) -> list[Span]:
    """Numbers without any prefix, up to 90 characters from other contact data."""
    out = []
    areas = _merge([(max(0, s.start - 90), min(len(text), s.end + 90)) for s in found])
    for a, b in areas:
        for m in NEARBY.finditer(text, a, b):
            if m.end() == b and b < len(text) and text[b].isdigit():
                continue
            if _is_phone(text, m.start(), m.end(), 8, 13):
                out.append(Span(m.start(), m.end(), PHONE_MARK))
    return out


# ---- where names may be -----------------------------------------------------------------------------

_LABELS = (
    # en
    r"contacts?|contacting|recruiters?|recruiting|recruitment|hiring manager|line manager|talent|sourcer|"
    r"questions?|queries|enquir\w+|inquir\w+|reach out|get in touch|in touch|apply to|send|speak|talk to|chat with|meet with|"
    r"interviews?|chat|meet|mentors?|future lead|entretiens?|colloqui\w*|gespräch\w*|gesprek\w*|"
    r"more information|further information|more details|report(?:s|ing)? (?:directly )?to|your manager|regards|sincerely|cheers|"
    r"posted by|interview(?:er)? with|hr|human resources|people partner|consultants?|call|email|e-mail|mail|"
    # de
    r"ansprechpartner\w*|ansprechperson\w*|kontakt\w*|rückfragen|fragen|bewerbung\w*|personal\w+|wende\w*|melde\w*|"
    r"verfügung|auskunft|auskünfte|grüße\w*|grüßen|recruiterin|telefon\w*|tel|"
    # fr
    r"recrut\w+|interlocut\w+|renseignements?|cordialement|contacter|contactez|candidatures?|adress\w+|"
    # nl
    r"contactpersoon|contact op|vragen|meer weten|informatie|bel|stuur|sollicit\w+|recruitment\w*|"
    # sv no da
    r"frågor|spørsmål|spørgsmål|rekryter\w+|rekrutter\w+|upplysningar|opplysninger|oplysninger|ansökan|ansøgning\w*|"
    r"henvendels\w*|facklig\w*|ring|leder|chef|søknad\w*|"
    # fi
    r"lisätie\w+|yhteyshenkil\w+|yhteydessä|yhteyttä|kysymyks\w+|kysy|rekrytoi\w+|konsult\w+|soita|"
    # es it pt
    r"contact[aeo]\w*|contatt\w+|contat\w+|reclutador\w*|preguntas|dudas|referente|selezion\w+|informazioni|recrutador\w*|"
    r"dúvidas|seleção|selección|"
    # pl cs sk lt lv et hu ro
    r"rekruter\w*|rekrutac\w+|pytan\w+|osoba kontaktowa|dotaz\w*|personalist\w*|náborář\w*|susisiek\w*|klausim\w*|atrank\w*|"
    r"teirau\w*|jautājum\w*|sazin\w+|personāl\w*|küsimus\w*|lisainfo\w*|personali\w*|värbami\w*|kapcsolat\w*|persoan\w+|"
    r"контакт\w*|рекрутер\w*|вопрос\w*|питан\w*|επικοινων\w*"
)
LABEL = re.compile(rf"(?<!\w)(?:{_LABELS})(?!\w)", re.I)
# Words and punctuation that may stand between a label and the name: "contact our recruiter, Jane".
_FILL = (r"(?:[\s,:;.\-\u2010-\u2015•|/(]|\b(?:our|your|the|a|with|to|is|are|via|through|by|at|on|or|and|me|us|please|directly|"
         r"head of \w+|manager|partner|person|consultant|advisor|for|this|role|position|job|co-?founders?|founders?|ceo|cto|current|colleagues?|specialist|lead|team|name|"
         r"ist|sind|dich|sie|sich|an|bei|gerne|direkt|frau|herrn?|unsere?r?m?|deine?r?|ihre?r?|zu|und|"
         r"op|met|onze|opnemen|te|nemen|dan|naar|bij|de|het|een|één|van|teamleiders?|teammanager|collega|"
         r"notre|votre|à|avec|auprès|par|m\.|mme|madame|monsieur|"
         r"vår|vårt|med|till|til|hos|på|og|och|rekrutterer|rekryterare|"
         r"con|nuestr[oa]|nostr[oa]|al|alla|"
         r"is|su|ar|ar mumis|z|s|se|na|pana|panią|pan|pani|paní|pane)\b)")
TIGHT = re.compile(
    r"(?<!\w)(?:(?:chats?|calls?|sessions?|interviews?|meetings?|conversations?|meet|engage|entretien|visio|échange|colloquio|call|"
    r"gespräch|gesprek|presentations?|présentation|intro|mentors?|your manager|dein\w* mentor\w*)(?: (?:with|avec|con|mit|met|by))?|"
    r"contact(?:ing|s|ez|er|e|o|ar|persoon)?(?: person)?|recruiter(?:in)?|hiring manager|ansprechpartner(?:in|innen)?|"
    r"ansprechperson(?:en)?|kontakt\w*|yhteyshenkil\w+|reach out|in touch|recrut\w+|rekryterare|rekrutterer|rekruter\w*|"
    r"(?:for|with) (?:any )?questions?|questions\?|fragen|vragen|frågor|spørsmål|spørgsmål|talk to|speak (?:to|with)|chat with|"
    r"report(?:s|ing)? (?:directly )?to|regards|grüße\w*|grüßen|cordialement|interlocut\w+|talent (?:acquisition )?partner|"
    r"susisiek\w*|sazin\w+|lisainfo\w*|consultants?|call|ring|bel|mail(?:tje)?|email|berichtje|bericht|appje|belletje|wende\w*|melde\w*|referente|контакт\w*)"
    rf"(?!\w){_FILL}{{0,8}}$", re.I)
INTRO = re.compile(
    r"(?:(?<!\w)(?i:hi|hello|hey|hallo|hoi|hej|moin|bonjour|hola|ciao|hei|tere|labas|sveiki|ahoj|cześć)(?!\w)\W{1,6}(?:\w+\W+){0,2}?"
    r"(?i:i['’]?m|i am|my name is|ich bin|mein name ist|ik ben|mijn naam is|je suis|je m['’]appelle|jag heter|jag är|jeg heter|jeg er|"
    r"soy|me llamo|sono|mi chiamo|olen|jestem|nazywam się|jsem|this is|here is)"
    r"|(?<!\w)(?i:my name is|mein name ist|mijn naam is|je m['’]appelle|jag heter|jeg heter|mi chiamo|me llamo|nazywam się))\s+")
SALUTE = re.compile(r"(?<!\w)(?:Frau|Herrn?|Hr\.|Fr\.|Mrs?\.?|Ms\.?|Miss|Mme|Mlle|Madame|Monsieur|M\.|Dhr\.|dhr\.|Mevr\.|mevr\.|"
                    r"mevrouw|meneer|Sig\.(?:ra)?|Sra?\.|Pan[ií]?|Pani|Dr\.|Prof\.|Dipl\.-\w+\.?|Ing\.|Mgr\.|Bc\.)\s+")
CJK_LABEL = re.compile(r"(?:担当者?|採用担当|담당자?|联系人|聯絡人|聯繫人)\s*(?:名|명)?\s*[::]\s*([\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]{2,8})")


def _merge(areas: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for a, b in sorted(areas):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        else:
            out.append((a, b))
    return out


def _around(text: str, start: int, end: int, before: int, after: int, lines_up: int, lines_down: int) -> tuple[int, int]:
    """Up to so many lines and characters around a position."""
    a, b = start, end
    for _ in range(lines_up + 1):
        a = text.rfind("\n", 0, a)
        if a < 0 or start - a > before:
            break
    a = max(a + 1 if a >= 0 else 0, start - before)
    for _ in range(lines_down + 1):
        b = text.find("\n", b + 1)
        if b < 0 or b - end > after:
            break
    b = min(b if b >= 0 else len(text), end + after)
    while a > 0 and text[a - 1].isalnum():  # never start inside a word
        a -= 1
    while b < len(text) and text[b].isalnum():
        b += 1
    return a, b


def _windows(text: str, found: Sequence[Span]) -> list[tuple[int, int]]:
    areas = [_around(text, s.start, s.end, 220, 160, 4, 3) for s in found if s.mark != NAME_MARK]
    areas += [_around(text, m.start(), m.end(), 220, 160, 4, 3) for m in MARK.finditer(text)]
    for m in LABEL.finditer(text):
        areas.append(_around(text, m.start(), m.end(), 60, 200, 0, 4))
    return _merge(areas)


@lru_cache(maxsize=1)
def _known_names() -> frozenset[str]:
    """Cities of several words, and brands and public figures named by many companies."""
    import geonamescache

    cities = geonamescache.GeonamesCache(min_city_population=15000).get_cities().values()
    lines = (Path(__file__).parent / "data" / "not_contacts.txt").read_text(encoding="utf-8").splitlines()
    return frozenset(c["name"].casefold() for c in cities if " " in c["name"]) | {
        w for w in lines if w and not w.startswith("#")}


# ---- names ---------------------------------------------------------------------------------------------

_UP = r"[A-ZÀ-ÖØ-ÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĴĶĹĻĽĿŁŃŅŇŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽȘȚΑ-ΩА-ЯЁІЇЄҐ]"
_TOKEN = rf"{_UP}[\w'’]*(?:-{_UP}?[\w'’]+)*"
_PARTICLE = (r"(?:van der|van den|van de|van het|van ['’‘]t|in ['’‘]t|von der|von dem|de la|de los|de las|de|del|della|di|da|do|dos|das|du|la|le|van|von|"
             r"zu|zur|ten|ter|el|al|bin|ben|af|av|st\.|'t|d['’]|O['’]|y|e)")
_GAP = r"[^\S\n]{1,2}"
CANDIDATE = re.compile(rf"(?<![\w@/])(?:{_TOKEN})(?:{_GAP}(?:(?:{_PARTICLE}{_GAP})?{_TOKEN}|{_UP}\.(?={_GAP}{_UP}))){{0,4}}")
_TOK = re.compile(rf"{_PARTICLE}(?={_GAP}{_UP})|{_TOKEN}|{_UP}\.")
_AFTER_COMPANY = re.compile(
    r"\s?(?:\+|(?:AG|GmbH|Ltd|Inc|LLC|LLP|SE|SA|NV|BV|B\.V|AB|AS|A/S|ApS|Oy|SpA|S\.p\.A|KG|OHG|PLC|plc|Corp(?:oration)?|"
    r"Co|Company|Group|Gruppe|Holding\w*|Foundation|Stiftung|University|Universit\w+|Hospital|Clinic|Klinik\w*|School|College|"
    r"Street|St|Avenue|Ave|Road|Rd|Drive|Lane|Boulevard|Blvd|Platz|Plaza|Park|Airport|Center|Centre|Institut\w*|Museum|"
    r"Bank|Hotel\w*|Restaurant\w*|Stadium|Building|Tower|House|Haus|Award|Prize|Method\w*|Act)\b)|[-\s]?(?i:str\.|stra(?:ß|ss)e|weg|"
    r"allee|platz|straat|laan|gatan|vej|gate|ulica|iela|gatvė)\b")
_FIRM_PAIR = re.compile(r"\b(?:Alice & Bob|Ben & Jerry|Reino & Aino|Marks & Spencer|Ernst & Young|Tom & Jerry|Mac & Jac)\b")
_AMP_AFTER = re.compile(rf"\s?&\s?(?!Team|Kolleg)({re.escape(NAME_MARK)}|[\w-]+)")
_AMP_BEFORE = re.compile(rf"(?:{re.escape(NAME_MARK)}|((?:[\w.-]+ ){{0,2}}[\w-]+))\s?&\s?$")
_BEFORE_COMPANY = re.compile(r"(?:\b(?:\d{4,6}|San|Santa|South|North|East|West|New|Mount|Lake|Port|Fort|São|Saint|St|Sankt|Los|Las|rue|avenue|place|boulevard|via|calle|ulica|ul\.|al\.|university of|city of|St\.)\s|@|/)$", re.I)
_ROLE_AFTER = re.compile(
    r"[ \t]*[,(|\n\u2010-\u2015-]{1,2}\s*(?:(?:our|onze|unser\w*|notre|vår|dein\w*|senior|sr\.?|lead|head of|corporate|internal|technical|"
    r"global|our|my|your|the|del|vp|chief|executive|general|regional|managing|country|current|director of|vp of|vp|manager|leiter\w*|leitung) ){0,3}(?:recruit\w*|recrut\w*|rekrut\w*|rekryt\w*|hr\b|human resources|"
    r"talent\w*|people\b|personal\w*|sourcer|team\s?(?:leider|lead|leiter|manager)\w*|ausbild\w*|manager|leiter\w*|chef\b|head\b|gründer\w*|kolleg\w*|collega|director\b|direct(?:eur|rice)\b|founder\b|co-?founder|"
    r"c[etpofmr]o\b|chief\b|"
    r"persoonlijk begeleider|regiomanager|rektor|enhetsleder|avdelingsleder|chargée? de|responsable)", re.I)
_STREET = re.compile(r"(?:stra(?:ß|ss)e|str|allee|platz|weg|gasse|gata|gatan|vej|straat|laan|plein)$", re.I)
# Words that make a pair of unknown capitalised words a house, a firm or a job and not a person.
_ORG_WORD = re.compile(r"(?:hotel|klinik|klinikum|krankenhaus|gesellschaft|verein|leitung|leiter|leiterin|leder|direktor\w*|referent\w*|"
                       r"verband|stiftung|zentrum|werke?|restaurant|gasthaus|gasthof|schule|stellvertr\w*|chef|vets|labs|studios?)(?:[ -]|$)", re.I)
_ROLE = frozenset(
    "dr prof ing iso gmbh ag ltd inc llc manager recruiter recruiting recruitment talent acquisition partner specialist team director head lead human resources people "
    "culture hr chief officer coordinator consultant engineer developer sales marketing office service center centre customer support "
    "contact email phone linkedin whatsapp careers career job jobs apply application privacy policy equal opportunity employer "
    "north south east west new united states kingdom europe germany deutschland france america monday tuesday wednesday "
    "thursday friday saturday sunday montag dienstag mittwoch donnerstag freitag january february march june july august september "
    "october november december januar februar märz juni juli oktober dezember google microsoft amazon facebook instagram xing "
    "youtube slack zoom teams excel hr-team".split())
_SURNAME_WORDS = frozenset("price long young rich love best power law field park stone day west north baker cook king "
                           "wood woods banks grant hunter fischer koch bauer weber schneider wagner richter".split())


def _low(token: str) -> str:
    return token.strip(".'’").casefold()


def _tokens(text: str, start: int, end: int) -> list[tuple[int, int, str]]:
    return [(m.start(), m.end(), m[0]) for m in _TOK.finditer(text, start, end)]


def _is_first(token: str) -> tuple[bool, bool]:
    """(is a first name, is a first name and nothing else)."""
    first, double, common, _ = vocabulary()
    parts = [p for p in _low(token).split("-") if p]
    if not parts or not all(p in first for p in parts):
        return False, False
    return True, len(parts) > 1 or (parts[0] not in double and parts[0] not in common)


def _surname_ok(token: str, strict: bool) -> bool:
    _, double, common, top = vocabulary()
    w = _low(token)
    if len(w) < 2:
        return token[:1].isupper()  # an initial
    if w in _ROLE or any(c.isdigit() for c in w):  # "Histopathologist PAHI6806"
        return False
    if w in _SURNAME_WORDS:
        return True
    if strict:
        return w not in common and w not in double
    return w not in top


def before_role(text: str, end: int) -> bool:
    return bool(_ROLE_AFTER.match(text, end))


_JOIN = r"(?:\s?[,/&+]\s?|\s(?:and|und|or|oder|en|of|óf|et|ou|e|y|o|og|och|eller|ja|tai|i|ir|un|või|a)\s){1,2}"
_JOIN_AFTER = re.compile(rf"{_JOIN}({_TOKEN})(?![\w-])")
_JOIN_BEFORE = re.compile(rf"(?<![\w@/-])({_TOKEN}){_JOIN}$")


# "Jane from our People team", "Jane (she/her)": only people are introduced like this.
_PERSON_AFTER = re.compile(
    r"[ \t]*(?:\((?:she|he|they|sie|er|zij|hij|elle|il|ella)\b|"
    r"(?:from|in|aus|von|vom|z|ze|från|fra|van|uit|de|du|del|della|dal) (?:(?:our|the|unser\w*|dem|der|ons|onze|het|notre|la|nostro|nuestro|"
    r"vårt|vores|vårt) )?(?:people|hr|human resources|talent|recruit\w*|recrut\w*|rekrut\w*|personal\w*)\b|"
    r"(?:helpt|hilft|vertelt|beantwortet|beantwoordt) (?:je|jou|u|dir|ihnen|dich|deine|ihre|al|graag|gern)\b|"
    r"(?:zu |gerne |direkt )?(?:kontaktieren|anrufen|anschreiben)\b|(?:freut|freuen) sich (?:auf|über)\b|(?:will|wird|zal) (?:contact|reach out|be in touch|call you|sich|contact)\b)", re.I)
# "Joan (Head of Growth)": written out as a role, so the word before it is a person and not a product.
_ROLE_IN_BRACKETS = re.compile(
    r" ?\((?:our |the |your |unser\w* |dein\w* )?(?:head of|director|direct(?:eur|rice)|team ?lead\w*|vp|chief|c[etpofm]o\b|co-?founder|founder|"
    r"gründer\w*|geschäftsführ\w*|people|talent|recruit\w*|hr\b|\w+ manager|\w+leit\w+|leit(?:er|ung)\w*)", re.I)
_FORMAL = re.compile(r"(?:Frau|Herrn?|Mrs?\.?|Ms\.?|Mme|Madame|Monsieur|Dhr\.|dhr\.|Mevr\.|mevr\.|mevrouw|Sig\.(?:ra)?|Pani|Pan|Paní)\s+(?:(?:Dr|Prof|Mag|Ing|med|jur)\.\s*|Dipl\.-\w+\.?\s*){0,3}$")


_WRITE_TO = re.compile(r"\b(?:[Ss]tuur|[Bb]el|[Mm]ail|[Aa]pp)\s$")  # "Stuur Jan gerust een berichtje"
# Words right before a first name that make it a contact or a manager: "send it to", "Best,", "our VP of Marketing,".
_TELLS = re.compile(
    r"(?:\b(?i:stuur|mail|bel|app|send|schick\w*|sende\w*|richte\w*|envoie\w*|envoy\w*|adresse[rz]\w*|skicka\w*|envía\w*|enviar?|invia\w*)\b[^.!?\n]{0,40}\s"
    r"(?:naar|to|an|à|till|til|a)\s"
    r"|\b(?i:interview|call|chat|conversation|gespräch|entretien|échange|meeting|case|gesprek|entrevista|colloquio|bel|app|mail|contact)\b[^.!?\n]{0,30}\s"
    r"(?:with|mit|avec|met|con|med)\s"
    r"|(?:^|\n)[ \t]*(?i:(?:kind |best |warm |many )?(?:best|cheers|regards|thanks|groet\w*|groeten|grüße|gruß|cordialement|mvh|hälsningar|saludos|saluti)),?\s+"
    r"|\b(?i:our|unser\w*|notre|onze|nuestr[oa]|nostr[oa]|vores|vår)\s(?:[\w&/-]+\s){0,3}?(?:(?:Co-)?C[A-Z]{1,3}O|(?:VP|Head|Director)(?:\s(?:of\s)?[\w&]+){0,3}|"
    r"\w*[Ll]eiter(?:in)?|Geschäftsführer(?:in)?|(?:[A-Z][\w&]+\s){0,3}(?:Manager|Lead|Director)(?:in)?|[Rr]ecruiter(?:in)?|[Ff]ounder)[,:]?\s)$")
_GOES_ON = re.compile(r" (?!(?:and|und|en|et|y|e|och|og|via|at|per|you|or|oder|of|sowie|who|die|der)\b)[^\W\d_]")  # "to Acme employees"
# "You report to Jane, our CTO", in the languages of the data
_REPORTS_TO = re.compile(r"\b(?:report\w*|rapport\w*|reporta\w*|riport\w*|berichte\w*|raport\w*|unterstell\w*)\b[^.!?\n]*\s$", re.I)
_OUR = re.compile(r",\s(?:(?:our|the|unser\w*|notre|onze|de|nuestr[oa]|nostr[oa]|il|la|nosso|nossa|vår\w*|vores|nasz\w*)\s)?"
                  r"(?:[\w&-]+\s){0,3}?(?:(?:Co-)?C[A-Z]{1,3}O|Head|VP|Director\w*|Direktor\w*|Lead|Leiter\w*|Manager\w*|Founder|Gründer\w*|Chief)\b")


# First words of towns, which the language model likes to take for people: "Dolní Bukovsko", "Bad Homburg".
_PLACE = re.compile(r"(?:Dolní|Horní|Nov[áéý]|Velk[áéý]|Mal[áéý]|Star[áéý]|Česk[áéý]|Nowy|Nowa|Stary|Stara|Woln[ay]|Bad|Sankt|St\.|San|Santa|"
                    r"São|Saint|Sainte|Los|Las|Fort|Mount|Port|Novi|Donj[ai]|Gornj[ai]|Castel|Monte)[ -](?=\w)")


class _Finder:
    """Names in one text. `tight` positions and model answers are computed once per window."""

    def __init__(self, text: str, contacts: Sequence[Span]) -> None:
        self.text = text
        self.contacts = sorted([*contacts, *(Span(m.start(), m.end(), m[0]) for m in MARK.finditer(text))])
        self.found: list[Span] = []

    def after_label(self, start: int) -> bool:
        before = self.text[max(0, start - 90):start]
        # Text already removed between the label and this name counts as filler.
        return bool(TIGHT.search(MARK.sub(" ", before)))

    def before_contact(self, end: int) -> bool:
        gap = 45
        for s in self.contacts:
            if 0 <= s.start - end <= gap:
                between = self.text[end:s.start]
                return between.count("\n") <= 1 and (len(between) <= 6 or bool(re.fullmatch(
                    r"[\s,:;.\-\u2010-\u2015|/(•]*(?:(?:via|at|on|på|per|par|by|unter|or|e|e-?mail|mail|tel\w*|tlf|mobil\w*|phone|t|m|p|puh|"
                    r"op|under|à|l['’]adresse|al|al numero|le|au|ou|using|over|with|de|di|adresse|mob|gsm|tlph|nr|"
                    r"epost|e-post|sähköposti\w*)\b[\s,:;.\-|/(]*){0,5}", between, re.I)))
        return False

    def before_role(self, end: int) -> bool:
        """'Jane Doe, Senior Recruiter' or 'Jane Doe (teamleider)'."""
        return before_role(self.text, end)

    def before_common(self, end: int) -> bool:
        """A job title in plain words and then contact data: 'Jane Doe Rektor 070-...'."""
        for s in self.contacts:
            if 0 <= s.start - end <= 50:
                between = self.text[end:s.start]
                words = re.findall(r"[^\W\d_]{2,}", between)
                return between.count("\n") <= 1 and all(w.casefold() in vocabulary()[2] for w in words)
        return False

    def _ampersand(self, start: int, end: int, name: str) -> bool:
        """'Morgan & Morgan' and 'Engel & Voelkers' are firms, 'Jane Doe & Joan Roe' are two contacts."""
        if _FIRM_PAIR.search(self.text, max(0, start - 12), end + 12) or re.search(r"[a-z][A-Z]\w{0,3}$", self.text[start:end]):  # SoFi &
            return bool(re.match(r"\s?&", self.text[end:end + 2]) or re.search(r"&\s?$", self.text[max(0, start - 2):start]))
        right = _AMP_AFTER.match(self.text, end)
        if right:
            word = right[1]
            if word != NAME_MARK and (not _is_first(word)[1] or word.casefold() == name.split()[-1]
                                      or f"{name} & {word.casefold()}" in _known_names()):
                return True
        left = _AMP_BEFORE.search(self.text, max(0, start - 60), start)
        if left and not left[0].startswith(NAME_MARK):
            words = left[1].split()
            if words[-1].casefold() == name.split()[0] or f"{words[-1].casefold()} & {name}" in _known_names():
                return True
            return not any(_is_first(w)[1] and not re.search(r"[a-z][A-Z]", w) for w in words[-3:])
        return False

    def company(self, start: int, end: int) -> bool:
        after = self.text[end:end + 20]
        name = " ".join(self.text[start:end].split()).casefold()
        if " " in name and (_STREET.search(name) or _ORG_WORD.search(name)):
            return True
        if name in _known_names() or (" " in name and re.search(r"['’]s$", name)):
            return True
        if self._ampersand(start, end, name) or _AFTER_COMPANY.match(after) or _BEFORE_COMPANY.search(self.text[max(0, start - 14):start]):
            return True
        return bool(re.match(r" \d{1,3}(?![\d/ .()\-\u2010-\u2015]*\d)", after))  # a street with a house number

    def add(self, start: int, end: int) -> None:
        if _PLACE.match(self.text, start, end):
            return
        words = re.findall(r"[^\W\d_]+", self.text[start:end])
        if all(w.isupper() for w in words) and (len(words) == 1 or max(map(len, words)) <= 4):
            return  # PIM, SAP FICO, MEA
        if re.match(r"[A-Za-z]", self.text[start]) and re.search(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", self.text[start:end]):
            return  # Japanese has no spaces: a product name and the words after it look like one word
        self.found.append(Span(start, end, NAME_MARK))

    def lists(self, a: int, b: int) -> None:
        """First names, and unknown words in a place where only a name makes sense."""
        for m in CANDIDATE.finditer(self.text, a, b):
            toks = _tokens(self.text, m.start(), m.end())
            i = 0
            while i < len(toks):
                i = self._one(toks, i) if toks[i][2][0].isupper() else i + 1

    def _one(self, toks: list[tuple[int, int, str]], i: int) -> int:
        """Try to read a name that starts at token i. Returns the next token to look at."""
        start, end, word = toks[i]
        is_first, sure = _is_first(word)
        upper = word.isupper() and len(word) > 1
        if is_first:
            j = i + 1
            if _BEFORE_COMPANY.search(self.text[max(0, start - 14):start]):
                return j
            strict = not sure
            while j < len(toks) and j - i <= 4:
                t = toks[j][2]
                if j > i + 1 and not toks[j - 1][2][0].isupper():  # "van Es": anything goes after a particle
                    j += 1
                    continue
                if t[0].isupper() and not _surname_ok(t, strict and not _is_first(t)[1]):
                    break
                if t[0].isupper() and len(t) > 1 and t.isupper() != upper and not t.endswith(".") and len(t) > 3:
                    break
                j += 1
            while j > i + 1 and (not toks[j - 1][2][0].isupper() or toks[j - 1][2].endswith(".") and j - i > 2):
                j -= 1
            while j > i + 2 and _ORG_WORD.search(toks[j - 1][2]):  # "Joan Doe Försäljningschef"
                j -= 1
            if j > i + 1:
                if not self.company(start, toks[j - 1][1]):
                    self.add(start, toks[j - 1][1])
                return j
            if (sure or word.casefold() not in vocabulary()[3]) and len(word) > 2 and not self.company(start, end) \
                    and (len(toks) == i + 1 or sure) and self._single(start, end, sure):
                self.add(start, end)
            return i + 1
        # Two or three words nobody knows, directly after a label or before contact data.
        if LABEL.fullmatch(word) or word.casefold() in ("kontakta", "kontakte"):
            return i + 1
        for k in range(i + 1, min(i + 4, len(toks))):
            if _is_first(toks[k][2])[1] and (k + 1 < len(toks)) and _surname_ok(toks[k + 1][2], False):
                return k  # "Vårdenhetschef Anna Svensson": the name starts later
        j = i
        while j < len(toks) and j - i < 4 and (not toks[j][2][0].isupper() or _surname_ok(toks[j][2], True)):
            j += 1
        if j - i >= 2 and toks[j - 1][2][0].isupper():
            s, e = start, toks[j - 1][1]
            words = [t for _, _, t in toks[i:j]]
            short = any(w.isupper() and len(w) <= 3 for w in words)  # "Metrostav CZ"
            if not short and not all(w.isupper() for w in words) and not self.company(s, e) and (
                    self.after_label(s) or self.before_contact(e) or self.before_role(e) or self.before_common(e)):
                self.add(s, e)
                return j
        return max(j, i + 1)

    def _single(self, start: int, end: int, sure: bool) -> bool:
        if self.after_label(start):
            return sure or self.before_contact(end)
        if self.before_contact(end) or sure and (self.before_role(end) or _PERSON_AFTER.match(self.text, end)):
            return True
        # "Uli, Sabine and Maria": two plain first names in a row are people, not places.
        if sure and any(m and _is_first(m[1])[1] and not m[1].isupper() for m in (
                _JOIN_AFTER.match(self.text, end), _JOIN_BEFORE.search(self.text, max(0, start - 40), start))):
            return True
        # A line that holds nothing but a first name, as in a signature.
        line_start = self.text.rfind("\n", 0, start) + 1
        rest = self.text[end:].split("\n", 1)[0]
        return sure and not self.text[line_start:start].strip(" -•") and not rest.strip(" ,.!")

    def models(self, a: int, b: int) -> None:
        for s, e in _model_people(self.text[a:b]):
            s, e = s + a, e + a
            toks = [t for t in _tokens(self.text, s, e)]
            while toks and (_low(toks[0][2]) in _ROLE or _low(toks[0][2]) in ("frau", "herr", "herrn", "mr", "mrs", "ms", "hi", "hallo")):
                toks.pop(0)
            while toks and not _surname_ok(toks[-1][2], False):
                toks.pop()
            if not toks or "\n" in self.text[toks[0][0]:toks[-1][1]]:
                continue
            s, e = toks[0][0], toks[-1][1]
            words = [t[2] for t in toks]
            if self.company(s, e) or any(_low(w) in _ROLE for w in words):
                continue
            rare = [w for w in words if len(w) > 2 and _surname_ok(w, True)]
            if len(words) >= 2 and len(words) <= 5 and rare and (
                    _is_first(words[0])[0] or self.after_label(s) or self.before_contact(e) or self.before_role(e)):
                self.add(s, e)

    def salutations(self, a: int, b: int) -> None:
        for m in SALUTE.finditer(self.text, a, b):
            c = CANDIDATE.match(self.text, m.end())
            if not c:
                p = re.match(rf"{_PARTICLE} (?={_UP})", self.text[m.end():m.end() + 20])
                c = CANDIDATE.match(self.text, m.end() + p.end()) if p else None
            if c:
                toks = _tokens(self.text, c.start(), c.end())
                keep = [t for t in toks[:4]]
                while keep and not _surname_ok(keep[-1][2], False):
                    keep.pop()
                if keep and not self.company(m.end(), keep[-1][1]):
                    self.add(m.end(), keep[-1][1])

    def intros(self) -> None:
        for m in INTRO.finditer(self.text):
            c = CANDIDATE.match(self.text, m.end())
            if not c:
                continue
            toks = _tokens(self.text, c.start(), c.end())[:3]
            if _is_first(toks[0][2])[0] or _surname_ok(toks[0][2], True):
                while len(toks) > 1 and not _surname_ok(toks[-1][2], False):
                    toks.pop()
                self.add(toks[0][0], toks[-1][1])

    def anywhere(self) -> None:
        """Names that need no contact data beside them, because their place says what they are:
        'Frau Jane Doe', 'Jane Doe, Head of Sales', or a line that is nothing but a full name."""
        for m in CANDIDATE.finditer(self.text):
            toks = _tokens(self.text, m.start(), m.end())
            for i, (start, end, word) in enumerate(toks):
                if not word[0].isupper() or not _is_first(word)[1] or word.isupper():
                    continue
                told = _WRITE_TO.search(self.text, max(0, start - 8), start) or _ROLE_IN_BRACKETS.match(self.text, end) or _PERSON_AFTER.match(self.text, end) or (
                    not _GOES_ON.match(self.text, end) and _TELLS.search(self.text, max(0, start - 80), start)) or (
                    _OUR.match(self.text, end) and _REPORTS_TO.search(self.text, max(0, start - 60), start))
                if told and i == len(toks) - 1 and not self.company(start, end):
                    self.add(start, end)
                if not 2 <= len(toks) - i <= 4 or not all(
                        _surname_ok(t, True) or _is_first(t)[0] for _, _, t in toks[i + 1:] if t[0].isupper()):
                    continue
                stop = toks[-1][1]
                name = self.text[start:stop]
                line_start = self.text.rfind("\n", 0, start) + 1
                line_end = self.text.find("\n", stop)
                rest = self.text[line_start:start] + self.text[stop:line_end if line_end >= 0 else len(self.text)]
                # A firm called like a person is named again and again; a contact person once or twice.
                alone = i == 0 and not rest.strip(" -•*|,.:") and self.text.count(name) <= 2
                if (alone or before_role(self.text, stop) or _TELLS.search(self.text, max(0, start - 80), start) or _FORMAL.search(self.text, max(0, start - 12), start)) \
                        and not self.company(start, stop):
                    self.add(start, stop)
                break

    def neighbours(self) -> None:
        """'Jane, Joan and Jack': a first name joined to a name we found, and full names close to it."""
        known = {(s.start, s.end) for s in self.found}
        for a, b in _merge([_around(self.text, s.start, s.end, 160, 160, 2, 2) for s in self.found]):
            self.lists(a, b)
        queue = [Span(m.start(), m.end(), NAME_MARK) for m in MARK.finditer(self.text) if m[0] == NAME_MARK] + self.found
        while queue:
            s = queue.pop()
            after = _JOIN_AFTER.match(self.text, s.end)
            before = _JOIN_BEFORE.search(self.text, max(0, s.start - 40), s.start)
            for start, end in [m.span(1) for m in (after, before) if m]:
                if (start, end) not in known and _is_first(self.text[start:end])[1] and not self.company(start, end):
                    known.add((start, end))
                    self.add(start, end)
                    queue.append(Span(start, end, NAME_MARK))

    def run(self) -> list[Span]:
        for a, b in _windows(self.text, self.contacts):
            self.lists(a, b)
            self.salutations(a, b)
            if _worth_a_model(self.text[a:b]):
                self.models(a, b)
        self.intros()
        self.anywhere()
        self.neighbours()
        for m in CJK_LABEL.finditer(self.text):
            self.add(m.start(1), m.end(1))
        return self.found


# ---- models ---------------------------------------------------------------------------------------------

_TWO_CAPS = re.compile(rf"{_UP}[\w'’-]+ (?:{_PARTICLE} )?{_UP}[\w'’-]+")
_GERMAN = re.compile(r"\b(?:und|der|die|das|für|mit|wir|sie|dich|bei)\b")


def _worth_a_model(text: str) -> bool:
    """Is there a pair of capitalised words of which at least one is unusual? Otherwise skip."""
    _, _, common, _ = vocabulary()
    return any(any(_low(w) not in common for w in re.split(r"[ ]", m[0]) if w[:1].isupper())
               for m in _TWO_CAPS.finditer(text))


@lru_cache(maxsize=3)
def _model(name: str) -> Any:
    import spacy

    keep = {"ner"}
    nlp = spacy.load(name)
    for pipe in list(nlp.pipe_names):
        if pipe not in keep:
            nlp.remove_pipe(pipe)
    return nlp


_SURROGATE = re.compile("[\ud800-\udfff]")


@lru_cache(maxsize=20_000)
def _model_people(text: str) -> tuple[tuple[int, int], ...]:
    """Character ranges that the models call a person."""
    # Bytes that are no UTF-8 are kept as lone surrogates, which spaCy refuses.
    text = _SURROGATE.sub("?", text)
    names = ["xx_ent_wiki_sm", "de_core_news_sm" if len(_GERMAN.findall(text)) >= 2 else "en_core_web_sm"]
    out: set[tuple[int, int]] = set()
    for name in names:
        out.update((e.start_char, e.end_char) for e in _model(name)(text).ents if e.label_ in ("PER", "PERSON"))
    return tuple(sorted(out))


# ---- the whole text ---------------------------------------------------------------------------------------

def names_in(text: str, spans: Iterable[Span]) -> set[str]:
    return {" ".join(text[s.start:s.end].split()) for s in spans if s.mark == NAME_MARK}


@lru_cache(maxsize=4096)
def name_pattern(names: frozenset[str], first_alone: bool = True) -> re.Pattern[str] | None:
    """Every full name wherever it stands, and its first name alone if it means nothing else.
    A first name found without a surname is not searched: many companies are called like a person."""
    full: set[str] = set()
    for name in names:
        words = name.split(" ")
        if len(words) < 2:
            continue
        full.add(r"[\s\u00a0]+".join(map(re.escape, words)))
        if first_alone and _is_first(words[0])[1] and len(words[0]) > 2:
            full.add(re.escape(words[0]) + r"(?:s|['’]s)?(?![\s\u00a0]" + _UP + r"[a-zß-ÿ])")
    if not full:
        return None
    return re.compile(r"(?<![\w@/-])(?:" + "|".join(sorted(full, key=len, reverse=True)) + r")(?![\w-])")


_PART_OF_NAME = re.compile(rf"(?:{_UP}[\w'’-]*|\b(?:the|der|die|das|zur|zum|im|le|la|de|het))[ ]$")


def spread(text: str, names: frozenset[str], first_alone: bool = True) -> list[Span]:
    pattern = name_pattern(names, first_alone) if names else None
    # "Aston Martin" and "die Linde" are no first names, even if a Martin and a Linde are contacts.
    return [Span(m.start(), m.end(), NAME_MARK) for m in pattern.finditer(text)
            if " " in m[0] or not _PART_OF_NAME.search(text, max(0, m.start() - 25), m.start())] if pattern else []


def strict_spans(text: str) -> list[Span]:
    """Emails, links to people and phone numbers only. For titles, places and other short fields."""
    out = list(_emails(text))
    if sum(c.isdigit() for c in text) >= 6:
        out += _phones(text)
    return out


def find(text: str, first_alone: bool = True) -> list[Span]:
    """All contact data of a longer text. first_alone=False: a page with several adverts, where the
    first name of one contact person can be a place or a company in another advert."""
    spans = strict_spans(text)
    if any(s.mark != LINK_MARK for s in spans) or MARK.search(text):
        anchors = [*spans, *(Span(m.start(), m.end(), EMAIL_MARK) for m in MARK.finditer(text))]
        spans += _phones_nearby(text, anchors)
    spans += _Finder(text, spans).run()
    spans += _phones_after_names(text, [
        *(s.end for s in spans if s.mark == NAME_MARK), *(m.end() for m in MARK.finditer(text) if m[0] == NAME_MARK)])
    names = frozenset(names_in(text, spans))
    spans += spread(text, names, first_alone)
    if not first_alone:
        # Still remove the first name alone in the neighbourhood of the full name.
        near = [_around(text, s.start, s.end, 1500, 1500, 60, 60) for s in spans
                if s.mark == NAME_MARK and " " in text[s.start:s.end]]
        for a, b in _merge(near):
            spans += [Span(s.start + a, s.end + a, s.mark) for s in spread(text[a:b], frozenset(names_in(
                text, [x for x in spans if a <= x.start and x.end <= b])))]
    return spans


def tidy(spans: Iterable[Span]) -> list[Span]:
    """Sorted and without overlaps; an email wins over the name inside it."""
    out: list[Span] = []
    for s in sorted(spans, key=lambda s: (s.start, -s.end)):
        if out and s.start < out[-1].end:
            if s.end > out[-1].end:
                out[-1] = Span(out[-1].start, s.end, out[-1].mark)
            continue
        out.append(s)
    return out


def replace(text: str, spans: Iterable[Span]) -> str:
    parts, at = [], 0
    for s in tidy(spans):
        parts += [text[at:s.start], s.mark]
        at = s.end
    return "".join([*parts, text[at:]])


def scrub(text: str) -> str:
    """Remove emails, phone numbers, links to people and names of contact persons."""
    return replace(text, find(text))


def scrub_short(text: str) -> str:
    """For titles and other short fields: names stay, or 'Contact Center Agent' would lose words."""
    return replace(text, strict_spans(text))
