"""Text normalisation shared by all parsers: HTML to text, contact removal, title/location/level."""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from functools import lru_cache

import geonamescache
import pycountry
from selectolax.lexbor import LexborHTMLParser as HTMLParser

BLOCK = {"p", "div", "li", "ul", "ol", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section"}


def html_to_text(value: str | None) -> str:
    if not value:
        return ""
    if "<" not in value and "&lt;" in value:
        value = html.unescape(value)
    if "<" not in value:
        return _tidy(html.unescape(value))
    tree = HTMLParser(value)
    for node in tree.css("script,style,noscript,svg"):
        node.decompose()
    for node in tree.css(",".join(BLOCK)):
        node.insert_after("\n")
        if node.tag == "li":
            node.insert_before("- ")
    root = tree.body or tree.root
    return _tidy(root.text(separator="") if root else "")


def _tidy(text: str) -> str:
    text = text.replace("\xa0", " ").replace("\u200b", "").replace("\x00", "")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\s*\n\s*", "\n", text).strip()


# ---- personal data -------------------------------------------------------------------------

EMAIL = re.compile(r"[\w.+'-]+\s?(?:@|\(at\)|\[at\])\s?[\w-]+(?:\s?\.\s?[\w-]+)*\.[a-z]{2,}", re.I)
PHONE = re.compile(
    r"(?<![\w/=.-])(?:"
    r"(?:\+|00)\d{1,3}[\s().\-/]*\d(?:[\s().\-/]{0,3}\d){6,12}"  # international
    r"|\(\d{3}\)\s?\d{3}[-.\s]\d{4}|\d{3}[-.]\d{3}[-.]\d{4}"  # north american
    r")(?![\w%])"
)
_DIGITS = r"[+(]{0,2}\d(?:[\s().\-/]{0,3}\d)"
PHONE_LABEL = re.compile(
    r"\b(?:(?:tel|tél|telf|phone|telephone|téléphone|telefon|telefono|teléfono|telefone|telefonas|"
    r"telefonnummer|rufnummer|puh|puhelin|tālr|tālrunis|tlf|mob|mobil|mobile|handy|whatsapp|"
    r"call us|call me)\b[\s.:]*(?:(?:nr|nummer|number|at|on|op|på|unter|under)\b[\s.:]*)?"
    + _DIGITS + r"{5,13}"
    # "ring mig på 25 46 53 02", "unter 040 75304", "au 012/345 678": a verb, or a small word and a
    # national number that starts with 0. Dates such as 01/02/2027 are left alone.
    r"|(?:ring|bel|call|contact|kontakt\w*|ruf\w*)\b[^\d\n]{0,14}" + _DIGITS + r"{7,12}"
    r"|(?:på|unter|op|au|on|at)\s+(?!\d{1,2}[./\-]\d{1,2}[./\-]\d)(?=0)" + _DIGITS + r"{7,12})(?!\w)",
    re.I,
)
# Two to three capitalised words after a label that announces a contact person.
_NAME = r"(?:[A-ZÀ-ÖØ-ÞĀ-Ž][\w'’\-]+ ){1,2}[A-ZÀ-ÖØ-ÞĀ-Ž][\w'’\-]+"
CONTACT = re.compile(
    r"((?i:contact(?: person)?|recruiter|hiring manager|talent (?:acquisition )?partner|"
    r"your contact|ansprechpartner(?:in)?|ihr kontakt|kontaktperson|kontaktinis asmuo|"
    r"kontaktpersona|kontaktisik|personvastutav|questions\?? contact|please contact|"
    r"reach out to|get in touch with)\s*(?:(?i:is|ist)\b)?\s*[:\-–]?\s*)" + _NAME
)

# "Hi, I'm Emilia, Head of Support": the author introduces themselves.
INTRO = re.compile(
    r"((?:\b[Hh]i|\b[Hh]ello|\b[Hh]ey)\W{1,6}(?:[Ii]['’]m|[Ii] am|[Mm]y name is)\s+)"
    r"[A-ZÀ-ÖØ-ÞĀ-Ž][\w'’\-]+(?:\s+[A-ZÀ-ÖØ-ÞĀ-Ž][\w'’\-]+){0,2}"
)
# "... daglig leder Linnea Eriksen tlf [phone removed]": a name right before contact data.
NAME_BEFORE = re.compile(r"\b" + _NAME + r"(?=[^\n\[]{0,15}\[(?:phone|email) removed\])")


def scrub_pii(text: str) -> str:
    """Remove emails, phone numbers and names that follow a contact label.

    A name without any label cannot be told from a product or a city by a rule, so it can remain.
    """
    text = EMAIL.sub("[email removed]", text)
    text = PHONE_LABEL.sub("[phone removed]", text)
    text = PHONE.sub("[phone removed]", text)
    text = NAME_BEFORE.sub("[name removed]", text)
    text = INTRO.sub(r"\1[name removed]", text)
    return CONTACT.sub(r"\1[name removed]", text)


# ---- titles and text identity ---------------------------------------------------------------

GENDER = re.compile(
    r"[(\[]\s*(?:all genders?|[mwfdxhvnk](?:\s*[/|,*.\-]\s*[mwfdxhvnk])+(?:\s*[/|]\s*\w+)?)\s*[)\]]"
    r"|\b[mwf]/[mwf](?:/[dx])?\b",
    re.I,
)


def fold(value: str) -> str:
    """Lower case, no accents, single spaces."""
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", value).strip().lower()


def norm_title(title: str) -> str:
    text = GENDER.sub(" ", title)
    text = re.sub(r"[^\w+#]+", " ", fold(text), flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def norm_location(location: str | None) -> str:
    return re.sub(r"[^\w]+", " ", fold(location or "")).strip()


def norm_company(name: str) -> str:
    text = re.sub(r"[^\w]+", " ", fold(name))
    legal = r"\b(uab|sia|as|ab|ou|oy|gmbh|ag|se|inc|llc|ltd|limited|corp|co|kg|plc|bv|nv|sa|srl|spa|aps)\b"
    out = re.sub(r"\s+", " ", re.sub(legal, " ", text)).strip()
    return out or text.strip()


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", fold(text))


def desc_hash(text: str) -> str | None:
    words = _words(text)
    if len(words) < 20:  # too short to identify a job
        return None
    return hashlib.sha256(" ".join(words).encode()).hexdigest()


def simhash(text: str) -> int | None:
    """64-bit simhash over 3-word shingles, as a signed integer for PostgreSQL."""
    words = _words(text)
    if len(words) < 20:
        return None
    counts = [0] * 64
    for shingle in {" ".join(words[i : i + 3]) for i in range(len(words) - 2)}:
        h = int.from_bytes(hashlib.blake2b(shingle.encode(), digest_size=8).digest(), "big")
        for bit in range(64):
            counts[bit] += 1 if h >> bit & 1 else -1
    value = sum(1 << bit for bit in range(64) if counts[bit] > 0)
    return value - (1 << 64) if value >= 1 << 63 else value


# ---- level, workplace, skills ----------------------------------------------------------------

LEVELS: list[tuple[str, re.Pattern[str]]] = [
    (name, re.compile(rf"\b(?:{words})\b", re.I))
    for name, words in [
        ("intern", r"intern|internship|trainee|apprentice\w*|working student|werkstudent\w*|"
                   r"praktik\w*|stagiaire|stage|ausbildung|praktikant\w*|graduate program\w*"),
        ("executive", r"chief \w+ officer|c[etfompi]o|vp|vice president|svp|evp"),
        ("director", r"director|head of|direktor\w*|directeur"),
        ("lead", r"lead|principal|staff|teamlead|team leader|teamleiter\w*|vadov\w*"),
        ("manager", r"manager|supervisor|leiter\w*"),
        ("senior", r"senior|sr|snr|expert|vyresn\w*|vecāk\w*|vanem\w*"),
        ("junior", r"junior|jr|entry[- ]level|graduate|new grad|jaunes\w*|noorem\w*"),
        ("mid", r"mid[- ]?level|intermediate|medior|mid"),
    ]
]


def detect_level(title: str) -> str | None:
    """Level from the title only. Unknown stays NULL; it is not guessed from the description."""
    for name, pattern in LEVELS:
        if pattern.search(title):
            return name
    return None


def detect_workplace(*values: str | None) -> str | None:
    text = " ".join(v for v in values if v).lower()
    if re.search(r"\bhybrid", text):
        return "hybrid"
    if re.search(r"\bremote\b|home ?office|work from home|nuotolin|attālināt|kaugtöö", text):
        return "remote"
    if re.search(r"\bon[- ]?site\b|\bin[- ]office\b", text):
        return "onsite"
    return None


# name -> pattern. Case matters for short names such as Go and R.
_SKILLS: dict[str, str] = {
    "python": r"(?i:\bpython\b)", "sql": r"(?i:\bsql\b)", "postgresql": r"(?i:\bpostgres(?:ql)?\b)",
    "mysql": r"(?i:\bmysql\b)", "mongodb": r"(?i:\bmongo(?:db)?\b)", "redis": r"(?i:\bredis\b)",
    "airflow": r"(?i:\bairflow\b)", "dbt": r"\bdbt\b", "spark": r"\b(?:Apache Spark|PySpark|Spark)\b",
    "kafka": r"(?i:\bkafka\b)", "snowflake": r"\bSnowflake\b", "bigquery": r"(?i:\bbig ?query\b)",
    "scrapy": r"(?i:\bscrapy\b)", "playwright": r"\bPlaywright\b", "selenium": r"\bSelenium\b",
    "web scraping": r"(?i:\b(?:web[- ]?)?(?:scraping|crawling|scraper|crawler)s?\b)",
    "etl": r"\bE(?:TL|LT)\b", "docker": r"(?i:\bdocker\b)", "kubernetes": r"(?i:\b(?:kubernetes|k8s)\b)",
    "aws": r"\b(?:AWS|Amazon Web Services)\b", "gcp": r"\b(?:GCP|Google Cloud)\b",
    "azure": r"\bAzure\b", "terraform": r"(?i:\bterraform\b)", "linux": r"(?i:\blinux\b)",
    "git": r"\b(?:Git|git)\b", "java": r"\bJava\b", "kotlin": r"\bKotlin\b", "scala": r"\bScala\b",
    "javascript": r"(?i:\bjavascript\b)", "typescript": r"(?i:\btypescript\b)",
    "react": r"\bReact(?:\.?js)?\b", "node.js": r"(?i:\bnode\.?js\b)", "vue": r"\bVue(?:\.?js)?\b",
    "angular": r"\bAngular\b", "go": r"\b(?:Golang|golang|Go(?= (?:developer|engineer|programming))"
                                     r"|(?<=, )Go(?=,| and| or))\b",
    "rust": r"\bRust\b", "c++": r"\bC\+\+", "c#": r"\bC#", ".net": r"(?<!\w)\.NET\b",
    "php": r"\bPHP\b", "ruby": r"\bRuby\b", "swift": r"\bSwift\b(?! code)", "r": r"\bR(?=,| or | and )"
    r"(?<=, R|\(R| R)", "pandas": r"(?i:\bpandas\b)", "pytorch": r"(?i:\bpytorch\b)",
    "tensorflow": r"(?i:\btensorflow\b)",
    "machine learning": r"(?i:\bmachine learning\b)", "llm": r"\bLLMs?\b", "fastapi": r"(?i:\bfastapi\b)",
    "django": r"(?i:\bdjango\b)", "flask": r"\bFlask\b", "graphql": r"(?i:\bgraphql\b)",
    "tableau": r"\bTableau\b", "power bi": r"(?i:\bpower ?bi\b)", "excel": r"\bExcel\b",
    "salesforce": r"\bSalesforce\b", "sap": r"\bSAP\b", "figma": r"\bFigma\b",
}
del _SKILLS["r"]  # single letter: too many false hits to be useful
SKILLS = {name: re.compile(p) for name, p in _SKILLS.items()}


def detect_skills(text: str) -> list[str]:
    return sorted(name for name, p in SKILLS.items() if p.search(text))


# ---- country ---------------------------------------------------------------------------------

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS",
    "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY",
    "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
    "WI", "WY", "DC",
}
CA_PROVINCES = {"ON", "QC", "BC", "AB", "MB", "SK", "NS", "NB", "NL", "PE"}
_EXTRA = {
    "usa": "US", "u.s.": "US", "u.s": "US", "u.s.a": "US", "us": "US", "united states": "US",
    "uk": "GB", "u.k.": "GB", "england": "GB", "scotland": "GB", "wales": "GB",
    "northern ireland": "GB", "great britain": "GB", "deutschland": "DE", "osterreich": "AT",
    "schweiz": "CH", "suisse": "CH", "espana": "ES", "italia": "IT", "polska": "PL",
    "nederland": "NL", "the netherlands": "NL", "holland": "NL", "belgie": "BE", "belgique": "BE",
    "sverige": "SE", "norge": "NO", "danmark": "DK", "suomi": "FI", "lietuva": "LT",
    "latvija": "LV", "eesti": "EE", "ceska republika": "CZ", "czech republic": "CZ",
    "south korea": "KR", "korea": "KR", "taiwan": "TW", "vietnam": "VN", "russia": "RU",
    "turkey": "TR", "turkiye": "TR", "uae": "AE", "dubai": "AE", "brasil": "BR", "mexico": "MX",
    "hong kong": "HK", "singapore": "SG", "bolivia": "BO", "moldova": "MD", "tanzania": "TZ",
    "iran": "IR", "venezuela": "VE", "macedonia": "MK", "ivory coast": "CI",
}


@lru_cache(1)
def _gazetteer() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    countries = {fold(c.name): c.alpha_2 for c in pycountry.countries}
    countries.update(_EXTRA)
    states = {
        fold(s.name): "US" for s in pycountry.subdivisions.get(country_code="US")
        if s.name not in {"Georgia"}
    }
    states.update({fold(s.name): "CA" for s in pycountry.subdivisions.get(country_code="CA")})
    cities: dict[str, tuple[int, str]] = {}
    data = geonamescache.GeonamesCache(min_city_population=15000).get_cities()
    for main_name in (False, True):  # official names win over alternative names
        for c in data.values():
            names = [c["name"]] if main_name else [n for n in c["alternatenames"] if len(n) > 4]
            for name in names:
                key = fold(name)
                size = c["population"] * (20 if main_name else 1)
                if key and size > cities.get(key, (0, ""))[0]:
                    cities[key] = (size, c["countrycode"])
    return countries, states, {k: v[1] for k, v in cities.items()}


@lru_cache(100_000)
def detect_country(location: str | None) -> str | None:
    """ISO code from free text such as 'Berlin, Germany' or 'Austin, TX'. NULL if unknown.

    Several places in one string: the first one that is recognised wins.
    """
    if not location:
        return None
    countries, states, cities = _gazetteer()
    first = re.split(r"[;|/]| or | and |\n", location)[0]
    for text in dict.fromkeys((first, location)):
        parts = [p.strip() for p in re.split(r"[,()\-–|;/·•:]", text) if p.strip()]
        for part in reversed(parts):
            key = fold(part)
            if key == "georgia" and any(cities.get(fold(p)) == "US" for p in parts):
                return "US"  # the state, not the country
            if key in countries:
                return countries[key]
        for part in reversed(parts):
            key = fold(part)
            token = part.strip()
            if len(parts) > 1 or token == location.strip():
                if token in US_STATES and len(parts) > 1:
                    return "US"
                if token in CA_PROVINCES and len(parts) > 1:
                    return "CA"
            if key in states:
                return states[key]
        for part in parts:
            key = fold(re.sub(r"(?i)\b(remote|hybrid|onsite|office|hq|greater|area|metro)\b", "", part))
            if key in cities:
                return cities[key]
        # "US Remote", "San Francisco CA": no comma to split on.
        if m := re.search(r"\b(USA?|UK)\b", text):
            return "GB" if m.group(1) == "UK" else "US"
        m = re.search(r"[a-z.] ([A-Z]{2})$", text.strip())
        if m and m.group(1) in US_STATES:
            return "US"
        words = fold(text)
        for name in sorted(countries, key=len, reverse=True):
            if len(name) > 3 and re.search(rf"\b{re.escape(name)}\b", words):
                return countries[name]
    return None


def country_code(value: str | None) -> str | None:
    """A country stated by the site, as a code or a name, to an ISO code."""
    if not value:
        return None
    value = value.strip()
    if len(value) == 2 and value.isalpha():
        code = {"UK": "GB"}.get(value.upper(), value.upper())
        return code if pycountry.countries.get(alpha_2=code) else None
    if len(value) == 3 and value.isupper():
        found = pycountry.countries.get(alpha_3=value)
        if found:
            return str(found.alpha_2)
    return _gazetteer()[0].get(fold(value))
