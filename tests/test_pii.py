"""Contact data in texts and raw responses. Every name, address and number here is invented."""

# ruff: noqa: E501
from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobradar import pii, pii_body, rawstore
from jobradar.crawler.robots import only_rules
from jobradar.parsers.base import ParseContext
from jobradar.parsers.platforms import greenhouse, teamtailor
from jobradar.pipeline.normalize import to_row

CODED = "".join(f"&#{ord(c)};" for c in "jane.doe@firma.de")
SECRET = re.compile(r"Doe|Muster|Jane|Erika|example\.(?:com|org)|555|612|1234", re.I)


@pytest.mark.parametrize("text", [
    "Any questions? Contact our recruiter, Jane Doe.",
    "Dein Kontakt\nErika Mustermann\nHuman Resources\n+49 30 1234 555",
    "Bei Fragen hilft dir Frau Mustermann gerne weiter: 030 / 1234555",
    "Neem contact op met Jane van der Doe (teamleider) via 06 - 12 34 55 51.",
    "Pour plus d'informations, contactez Jane Doe : jane.doe@example.com",
    "Har du frågor? Kontakta Jane Doe, rekryterande chef, 070-123 45 55",
    "Har du spørgsmål, så ring til Jane Doe på 12 34 55 51",
    "Lisätietoja antaa Jane Doe, puh. 040 123 4555",
    "Para más información escribe a Jane Doe, jane.doe@example.com",
    "Per informazioni: Jane Doe, tel. 02 1234 5551",
    "Osoba kontaktowa: Jane Doe, tel. 612 345 551",
    "Kontaktinis asmuo Jane Doe, tel. 8 612 34555",
    "Kontaktpersona: Jane Doe, tālr. 21234555",
    "Kontaktisik Jane Doe, tel 512 3455",
    "Kontaktní osoba: Jane Doe, 612 345 551, jane.doe@example.com",
    "Best regards,\nJane Doe\nTalent Partner",
    "Apply: https://www.linkedin.com/in/jane-doe-1234/ or jane.doe [at] example [dot] com",
    "You will report to Jane Doe, our VP of Sales.",
])
def test_contacts_in_many_languages(text: str) -> None:
    assert not SECRET.search(pii.scrub(text)), pii.scrub(text)


@pytest.mark.parametrize("text", [
    "Contact Center Agent wanted. You contact customers of Royal Bank by phone and email.",
    "Our recruiter will call you. Hiring Manager interview, then Technical Interview.",
    "Offices in San Francisco, New York and Santa Clara. Questions? Use the form.",
    "Marie-Curie-Straße 12, 80331 München. Kontakt über das Formular.",
    "Ref 2026-123456, 45 000 - 60 000 EUR, from 01.02.2027 to 31.03.2028, shift 0900-1730",
    "Questions about id 08837152-1644-46e4-93fd-2dcc5f129f34? See https://example.net/jobs/0612345678",
    "All emails come from @example.net addresses.",
])
def test_ordinary_text_stays(text: str) -> None:
    assert pii.scrub(text) == text


def test_name_is_removed_everywhere_once_known() -> None:
    out = pii.scrub("Jane Doe leads the team.\n" + "We build pipelines. " * 40 + "\nContact: Jane Doe. Jane answers fast.")
    assert "Jane" not in out and "Doe" not in out and out.count("[name removed]") == 3


def test_titles_keep_their_words() -> None:
    assert pii.scrub_short("Contact Center Manager - Jordan") == "Contact Center Manager - Jordan"
    assert pii.scrub_short("Recruiter (jane@example.com)") == "Recruiter ([email removed])"


def test_json_keeps_its_form_and_loses_contacts() -> None:
    job = {
        "id": 4123456789, "absolute_url": "https://x.test/jobs/4123456789", "title": "Contact Center Agent",
        "updated_at": "2026-12-01T10:00:00-05:00", "location": {"name": "Berlin"},
        "content": "&lt;p&gt;Questions? Contact &lt;b&gt;Jane Doe&lt;/b&gt; at "
                   "&lt;a href=&quot;mailto:jane.doe@example.com&quot;&gt;jane.doe@example.com&lt;/a&gt; &amp;amp; apply&lt;/p&gt;",
        "metadata": [{"id": 1, "name": "Recruiter", "value": {"user_id": 5, "name": "Jane Doe", "email": "j@example.com"},
                      "value_type": "user"}, {"id": 2, "name": "Hiring Manager", "value": "Jane Doe"},
                     {"id": 3, "name": "Team", "value": "Data"}]}
    body = json.dumps({"jobs": [job], "meta": {"total": 1}}, separators=(",", ":")).encode()
    clean = pii_body.clean_body(body)
    assert not re.search(rb"Jane|Doe|example\.com", clean)
    assert b'"value":"Data"' in clean and b'","title":"Contact Center Agent"' in clean
    ctx = ParseContext("https://x.test", "feed", "x", datetime(
        2026, 12, 2, tzinfo=UTC))
    before, after = greenhouse(body, ctx).jobs[0], greenhouse(clean, ctx).jobs[0]
    assert to_row(before, ctx.captured_at) == to_row(after, ctx.captured_at)
    assert pii_body.clean_body(clean) == clean


def test_html_page() -> None:
    page = """<html><head><title>Fitter</title><script type="application/ld+json">
    {"@type":"JobPosting","title":"Fitter","description":"<p>Ask <b>Jane<\\/b> Doe, jane@example.com<\\/p>",
     "hiringOrganization":{"@type":"Organization","name":"Acme","telephone":"+49 30 1234555"},
     "applicationContact":{"@type":"ContactPoint","name":"Jane Doe","email":"jane@example.com"}}</script></head>
    <body><h1>Fitter</h1><p>Kontakt</p><img src="/team/jane-doe.jpg" alt="Jane Doe"><p>Jane <b>Doe</b></p>
    <a href="tel:+49301234555">+49 30 <span>1234</span>555</a> <a href="/jobs/123">More</a>
    <a href="mailto:jane@example.com?subject=Fitter%20Berlin">jane&#64;example.com</a>
    <span data-cfemail="a1b2c3">x</span><script>window.X = {"recruiterName":"Jane Doe","n":[1, 2],"t":"Fitter in Berlin"};
    call('{\\"email\\":\\"jane@example.com\\"}')</script></body></html>"""
    out = pii_body.clean_body(page.encode()).decode()
    assert not re.search(r"Jane|Doe|example\.com|1234|a1b2c3", out, re.I), out
    for kept in ('href="/jobs/123"', "<h1>Fitter</h1>", '"n":[1, 2],"t":"Fitter in Berlin"', '"name":"Acme"',
                 "mailto:?subject=Fitter%20Berlin"):
        assert kept in out
    data = re.search(r'ld\+json">(.*?)</script>', out, re.S)
    assert data and json.loads(data[1])["title"] == "Fitter"


def test_rss_feed() -> None:
    feed = ("<?xml version='1.0'?><rss><channel><title>Acme</title><item><title>Cook</title>"
            "<link>https://x.test/jobs/123456-cook</link><pubDate>Tue, 01 Dec 2026 10:00:00 +0100</pubDate>"
            "<description>&lt;p&gt;Kontakta Jane Doe p&#229; 070-123 45 55&lt;/p&gt;</description></item></channel></rss>")
    clean = pii_body.clean_body(feed.encode())
    assert b"Doe" not in clean and b"070" not in clean
    ctx = ParseContext("https://x.test/jobs.rss", "feed", "x", datetime(
        2026, 12, 2, tzinfo=UTC))
    a, b = teamtailor(feed.encode(), ctx).jobs[0], teamtailor(clean, ctx).jobs[0]
    assert (a.external_id, a.url, a.title, a.published_at) == (b.external_id, b.url, b.title, b.published_at)


@pytest.mark.parametrize("codec", ["utf-8", "windows-1257", "utf-16"])
def test_other_encodings(codec: str) -> None:
    page = f'<html><meta charset="{codec}"><p>Kontaktpersona: Jane Doe, tālr. 21234555 šodien</p></html>'
    clean = pii_body.clean_body(page.encode(codec))
    assert "šodien" in clean.decode(codec) and "Doe" not in clean.decode(codec)


def test_only_text_is_stored() -> None:
    for body in (b"%PDF-1.7 ...", b"\x89PNG\r\n", b"PK\x03\x04abc", bytes(range(256)) * 9):
        with pytest.raises(rawstore.NotText):
            rawstore.save(body)


async def test_store_never_sees_contacts() -> None:
    body = ("<p>" + "We build pipelines. " * 200 + "Contact Jane Doe, jane@example.com</p>").encode()
    sha = await rawstore.save_async(body)
    assert sha == rawstore.save(body)
    assert b"Doe" not in rawstore.load(sha) and b"example.com" not in rawstore.load(sha)


def test_hostile_input_takes_no_time() -> None:
    start = time.monotonic()
    for piece in ("<a href=\"", "+1 2 3 4 5 6 ", "a.", "Jane ", "@", "contact ", "&lt;", "0 1 ", "<!--", "{\"a\":[", "van der "):
        pii_body.clean_body((piece * (40_000 // len(piece))).encode())
    assert time.monotonic() - start < 60


def test_robots_comments_are_dropped() -> None:
    text = "# Jane Doe, jane@example.com\nUser-agent: *  # hi\nDisallow: /private\n<p>no</p>\nSitemap: https://x.test/s.xml"
    assert only_rules(text) == "User-agent: *\nDisallow: /private\nSitemap: https://x.test/s.xml"


@pytest.mark.parametrize("text, gone", [
    ("Questions? Uli, Sabine, Maria und Xenia unter der E-Mail-Adresse a@example.com", ["Uli", "Sabine", "Maria", "Xenia"]),
    ("Your recruiting partner for this role is Johnny (he/him).", ["Johnny"]),
    ("Interview: meet Sandra Doe, Payables, and Katrin from our People team", ["Sandra", "Katrin"]),
    ("Meet the Talent team, Rachel U. first", ["Rachel"]),
    ("Wir bauen Software.\nVielen Dank\nIsabel Musterfrau", ["Isabel", "Musterfrau"]),
    ("Work directly with Abigail Exampleton, Head of Global Revenue, on plans", ["Abigail", "Exampleton"]),
    ("Je rapporteert aan Roel, onze CISO, die je de ruimte geeft", ["Roel"]),
    ("Du berichtest direkt an Thomas, unseren CTO", ["Thomas"]),
    ("Reporting: directly to Thibaud, Co-CEO, as part of the team", ["Thibaud"]),
    ("Schrijf een motivatie en stuur deze naar Remco. Heb je nog vragen?", ["Remco"]),
    ("Liever even iemand spreken? Simon helpt je graag.", ["Simon"]),
    ("We look forward to meeting you soon!\nBest, Anabel\nPeople Team", ["Anabel"]),
    ("Herr Dr. Gunther Mustermann\nZentraler Leiter EDV", ["Gunther", "Mustermann"]),
    ("Reporting to our VP of Marketing, Mike you will work alongside others", ["Mike"]),
    ("Du arbeitest eng mit unserer Kaufmännischen Leiterin Anabel und unserem Geschäftsführer Malte", ["Anabel", "Malte"]),
    ("Ansprechpartner\nJennifer Muster & Franz Beispiel\nDatenschutz", ["Jennifer", "Muster", "Franz", "Beispiel"]),
    ("Contact Jennifer Doe & Peter Roe, jobs@example.com", ["Jennifer", "Peter"]),
    ("Interview with Theo Doe, then we decide", ["Theo", "Doe"]),
    ("Bel of app gerust met Wouter van 't Voorbeeld 06 1234 5678", ["Wouter", "Voorbeeld"]),
    ("Anabel freut sich auf deine Nachricht", ["Anabel"]),
    ("Zögere bitte nicht, Ricardo zu kontaktieren!", ["Ricardo"]),
    ("Du arbeitest eng mit Konrad (Head of Growth) zusammen", ["Konrad"]),
    ("Στείλε το βιογραφικό σου ή απευθύνσου στο 2810000123 (Δευτέρα)", ["2810000123"]),
])
def test_first_names_of_contacts(text: str, gone: list[str]) -> None:
    out = pii.scrub(text)
    assert not [g for g in gone if g in out], out


def test_escapes_in_scripts_survive() -> None:
    """Data of a page inside a JavaScript string: a cut that takes half of an escape breaks the page."""
    inner = json.dumps({"name": "Jane Doe", "href": "https://www.linkedin.com/in/jane-doe-1/?x=1", "url": "/a",
                        "note": "Write to\njane@example.com or\n+49 30 1234567", "mail": "mailto:jane@example.com"})
    page = f"<p>Your recruiter: Jane Doe</p><script>self.__next_f.push({json.dumps([1, inner])})</script>"
    out = pii_body.clean_body(page.encode()).decode()
    data = json.loads(json.loads(re.search(r"push\((.*)\)</script>", out)[1])[1])  # type: ignore[index]
    assert data["url"] == "/a" and not re.search(r"Jane|jane|1234567", out), out


def test_name_beside_a_contact_link() -> None:
    page = b"<html><h2>Your team</h2><div><p>Jane Doe</p><a href='https://www.linkedin.com/in/jane-doe'>Profile</a></div>"
    assert b"Jane" not in pii_body.clean_body(page)


def test_bytes_that_are_no_utf8() -> None:
    body = "<p>Kontakt: Jane Doe ©, jane@example.com</p>".encode("latin-1")
    out = pii_body.clean_body(body)
    assert b"Doe" not in out and b"\xa9" in out


def test_a_body_that_cannot_be_cleaned_is_not_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(body: bytes) -> bytes:
        raise RuntimeError

    monkeypatch.setattr(rawstore, "RAW", tmp_path)
    monkeypatch.setattr(rawstore, "clean_body", broken)
    with pytest.raises(rawstore.NotText):
        rawstore.save(b"<p>x</p>")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("text", [
    "Consultant Histopathologist PAHI6806\nContact the department", "Kontakt: Metrostav CZ, a.s.",
    "M 1-2026-000963-8a70a682a1efde", "INTER - BANK ACCOUNTING MG - 01.00.02.01.00.1",
])
def test_codes_and_job_words_stay(text: str) -> None:
    """Found by comparing every cleaned file with its original."""
    assert pii.scrub(text) == text


@pytest.mark.parametrize("markup", [
    '<a rel=""index,follow" >x</a> <p>jane.doe@firma.de</p> <b title="y">z</b>',  # a stray quote must not hide the text behind it
    '<p"><div>jane.doe@firma.de</div><i class="a">',
    '<a data-id="mailto:jane.doe@firma.de">x</a>',
    '<a class="jane.doe@firma.de">x</a>',
    "<p>jane.doe@big\u2011firma.de</p>",
    "<style>/* Theme by Jane <jane.doe@firma.de> */ @media (width > 1px) { a { color: red } }</style>",
    '<a href="http://mailto:jane.doe@firma.de/">x</a>',
    '<a href="http://jane.doe@firma.de/">x</a>',
    '<a href="https://outlook.office365.com/book/jane.doe@firma.de/">x</a>',
    '<a style="href:jane.doe@firma.de;target:_self;">x</a>',
    f'<!-- <p title="old advert">{CODED}</p> -->',
    f'<script>a={{b:"<a href=\\"{CODED}\\">"}}</script>',
])
def test_addresses_in_broken_markup(markup: str) -> None:
    done = pii_body.clean_html(markup)
    assert "doe" not in done and "&#64;" not in done


@pytest.mark.parametrize("markup", ['<a url="tel:+4930123456">x</a>', "<a onclick=\"location.href='tel:030123456'\">x</a>",
                                    '<a href="Tel.: +4930123456">x</a>', '<a href="+49 30 123456">x</a>', "<p>+371 67 50 00 00</p>",
                                    "<p>a +36 30/123-4567-es</p>", "<b>Vilnius</b><b>+370 5 123 4567</b><b>Send</b>",
                                    "<p>+37051234567Send</p>", '<a data-trackid="Call +47 123 45123">x</a>', "<b>Vilnius</b><b>&#043;370 5 123 4567</b>", "<p>00 353 1 240 1234</p>", "<p>+49-30-2025-2000</p>",
                                    '<p>{"ID": "+65 6123 1241"}</p>',
                                    '<script>f({text: "0049 6033 / 123 456"})</script>', "<a href='/es/tel: +37051234567/'>x</a>",
                                    '<a href=\\"tel:01701234567\\">x</a>',
                                    '<script>f("tel. +370\\\\u0026nbsp;686 12345")</script>',
                                    "<a onclick=\"gtag('event', {'label': '+49 451 1234567'})\">x</a>"])
def test_numbers_in_broken_markup(markup: str) -> None:
    assert not re.search(r"\d{3}", pii_body.clean_html(markup))


@pytest.mark.parametrize("markup", ['<img src="/logo@2x.png">', '<script src="https://cdn.example/npm/swiper@10/swiper.js"></script>',
                                    '<script src="https://cdn.example/lodash@4.17.21/lodash.min.js"></script>',
                                    "<script>d.setTime(d.getTime()+31536000000);</script>",
                                    "<style>/*!@.card*/.card.sc-x{a:b} a\\\\@x-large.sc-y{b:c} @media (width>1px){}</style>"])
def test_files_with_an_at_sign_stay(markup: str) -> None:
    assert pii_body.clean_html(markup) == markup


def test_addresses_used_as_keys() -> None:
    assert pii_body.clean_json('{"jobs@firma.de": "orders", "@type": "x"}') == '{"removed": "orders", "@type": "x"}'


def test_full_name_beside_a_phone_number_in_json() -> None:
    done = json.loads(pii_body.clean_json('[{"id": 4}, "Sabine Mustermann", "+49 30 1234567", "a@firma.de", "Thomas Musterfrau"]') or "")
    assert done == [{"id": 4}, "", "[phone removed]", "[email removed]", ""]
    keep = '{"title": "Erika Mustermann Fellow", "location": "San Francisco", "phone": ""}'
    assert pii_body.clean_json(keep) == keep


@pytest.mark.parametrize("text", [
    "E-post: jane.muster@firma", "of mail naar j.muster@firma,com", "Email sbrown@firma with your CV", "[name removed] (lee@firma)",
    "https://x.example/?data=05%7C01%7Cjane.muster%40firma.example%7Cfe8", "parts\u2064@\u2064firma.example"])
def test_addresses_in_odd_spellings(text: str) -> None:
    done = pii.scrub(text)
    assert "[email removed]" in done and "firma" not in done


@pytest.mark.parametrize("text", ["Lambda@Edge", "Life@Westernacher", "un electromecánic@ para", "Follow @Lifeatupstream", "AE @Automat:",
                                  "emails to sales@ and info@", "keydown.esc@window", "com.eni.core.Link@d3665ea", "Comscore @ plan, CEO @ Nu"])
def test_an_at_sign_that_is_no_address(text: str) -> None:
    assert pii.scrub(text) == text


@pytest.mark.parametrize("text", [
    "kan du ringe på 73 21 43 65 og oplyse", "INFORMATION. 973-3212340 OUR LOCATION", "Recruiterin 0228 - 2012134 (Mo)",
    "Πληροφορίες : 210-8123412 Η", "-📞920 12 355 Mats", "kontorschef 0346-512 93. Facklig", "Tel. 040 - 720 12 661 per Mail",
    "via 06-48123141of stuur een mail", "contacter au 460 8123 si tu", "[name removed]: 930 12 71 Firma", "CV al: 5563512909",
    "[name removed] (02219128412237).", "via jane@x.example en 0657412377", "salgsleder kari muster 40512133", "contáctanos al 5563512909",
    "[phone removed] 140 12 90 / [phone removed]", "+[phone removed] / 933 5123 Mail: x", "Tel: 087-1812385Contact", "WhatsApp: 015140512804Gehalt", "WhatsApp: 0160-12309912ÜBER",
    "kontakttālruni:24412189.", "puhelimitse 044 044 7123 tai", "Contact No: 087 7712588", "Ph# 7276512477 |", "Kids 651.12.72.02 Kids", "Kari Muster 97123649 (om"])
def test_phone_numbers_in_odd_spellings(text: str) -> None:
    assert "[phone removed]" in pii.scrub(text)


@pytest.mark.parametrize("text", [
    "EU 2016/679", "kl. 08.00-16.30", "lön på 25 000 kr", "3.000 – 3.500 Euro", "Req ID: 2273506420", "sista dag 20261231",
    "IEC 62443-4-2", "konto nr 12345678", "[name removed], 2027-01-04 to 2027-07-30", "start på 20270301", "cost centre 0022 - 9085500", "0170 - 8200170"])
def test_numbers_that_are_no_phones(text: str) -> None:
    assert pii.scrub(text) == text


def test_numbers_only_the_finished_body_shows() -> None:
    page = ('<a href="https://Tell:06 - 11121517">x</a><script>self.push([1,"\\"href\\":\\"tel: 2722 691-512\\""])</script>'
            '<script>y("Tel: <a href=\\"tel:\\">0170 1812920<\\/a>")</script><script>x({telephone:"38 12 72 72",id:"38127273",phone:38127274})</script><p class="Paragraph SCXW161234937">telt</p>')
    done = pii_body.clean_body(page.encode()).decode()
    assert "1112" not in done and "691" not in done and "1812920" not in done and "38 12" not in done
    assert "38127273" in done and "38127274" in done and "SCXW161234937" in done


def test_odd_addresses_in_pages() -> None:
    page = ('<a href="#MAIL:&#97;&#107;&#114;(at)firma.example">x</a><input value=\'employee_email=jane.muster%40firma.example\'>'
            '<script>self.push([1,"{\\"children\\":\\"jane.muster@hy\u2011motor.example\\"}"])</script>')
    done = pii_body.clean_html(page)
    assert "firma" not in done and "muster" not in done and "&#107;" not in done


def test_name_with_a_role_beside_a_number() -> None:
    done = pii_body.clean_json('["Jennifer Mustermann | HR Business Partner", 5, "[phone removed]"]') or ""
    assert "Mustermann" not in done


@pytest.mark.parametrize("text", ["Contact: hr@x.example. Vragen? Bel Jennifer Mustermann Corporate Recruiter via 06 12345678",
                                  "Stuur Jennifer gerust een berichtje: hr@x.example"])
def test_name_before_a_role_without_comma(text: str) -> None:
    assert "Jennifer" not in pii.scrub(text)


@pytest.mark.parametrize("text", ["Contact: jobs@x.example\nEngel & Völkers", "Call us: 030 1234567, Morgan & Morgan is proud",
                                  "Contact Alice & Bob at jobs@x.example", "Mail hr@x.example. Benefits at SoFi & Galileo page"])
def test_firms_with_an_ampersand_stay(text: str) -> None:
    firm = re.search(r"[\w]+ & \w+", text)
    assert firm and firm[0] in pii.scrub(text)


def test_name_beside_a_masked_number() -> None:
    done = json.loads(pii_body.clean_json('[{"id": 4}, "Sabine Mustermann", "[phone removed]"]') or "")
    assert done == [{"id": 4}, "", "[phone removed]"]


def test_places_after_the_same_words_stay() -> None:
    text = "You report to our VP of Marketing, Austin office. Send resumes to Osmo employees. Send samples to Paris. Our Sales Manager Dallas role is open."
    assert pii.scrub(text) == text


@pytest.mark.parametrize("markup", ["<style>@font-face{src:url(data:font/woff2;base64,%s)} @media (x){}</style>",
                                    "<p>a@b %s</p>", "<p title='a@b %s'>x</p>", "<script>x='a@b %s'</script>",
                                    '{"a": "a@b %s"}', "<img src='data:image/png;base64,%s@'>", '<a rel=""x" %s >y@z</a>'])
def test_long_words_do_not_stop_the_crawler(markup: str) -> None:
    started = time.monotonic()
    pii_body.clean_body((markup % ("aB3+" * 100_000)).encode())
    assert time.monotonic() - started < 10


def test_town_beside_contact_data_stays() -> None:
    text = "Kontakt: Dolní Bukovsko, Libochovice\nJana Mustermannová, jana@firma.cz"
    done = pii.scrub(text)
    assert "Dolní Bukovsko, Libochovice" in done and "Jana" not in done


@pytest.mark.parametrize("value", ["Summit, NJ 07901-2140", "São Paulo - SP, 01333-010", "Camden, NJ 08102 | 39.944786 | -75.121724",
                                   "MG - 01.001.01.05.01.01.01.00.02.01.00.1", "Azubi ab 07.2027 / 08.2027", "0022 - 9085500",
                                   "Aalekistevej 168-172 2720 Vanløse"])
def test_postcodes_and_codes_stay(value: str) -> None:
    assert pii.scrub_short(value) == value and pii.scrub(value) == value


def test_adverts_inside_strings_of_a_script() -> None:
    nuxt = ('<script>window.__NUXT__=(function(a,b){return {id:"0063212713",text:"\\u003Cp\\u003EIf you have questions, please contact '
            'the hiring manager, (Sabine Mustermann), by phone at 044 044 5123 or by email at sabine.mustermann(at)\\u003Ca\\u003Efirma.example'
            '\\u003C\\u002Fa\\u003E.\\u003C\\u002Fp\\u003E",css:"a { color: red; margin: 0 1px 2px 3px }"}}("x y z",1))</script>')
    done = pii_body.clean_body(nuxt.encode()).decode()
    assert "ustermann" not in done and "5123" not in done and "firma" not in done
    assert 'id:"0063212713"' in done and "color: red; margin: 0 1px 2px 3px" in done and done.endswith('("x y z",1))</script>')


def test_rows_of_react_inside_a_script() -> None:
    row = '4:["$","p",null,{"children":["Kontakt: Sabine Mustermann, Tel: 087-1812385Contact ",["$","br","4",{"id":"0063212713"}]]}]\n5:I[57121,[],""]'
    page = f"<html><body><script>self.__next_f.push([1,{json.dumps(row)}])</script></body></html>"
    done = pii_body.clean_body(page.encode()).decode()
    assert "Mustermann" not in done and "1812385" not in done
    inner = json.loads(done[done.index('[1,'):done.index(")</script>")])[1]
    assert json.loads(inner.split("\n")[0][2:])[3]["children"][1][3]["id"] == "0063212713" and inner.endswith('5:I[57121,[],""]')


@pytest.mark.parametrize("code", [
    "var a='it\\'s fine', b=\"x\"; if(a&&b){call('Phone Number is required', 12345678)}", "x('a b c d e f g h i',\"q r s t\")",
    "s.push(\"\\x3cdiv class='a b c'\\x3e\")", "x=`<path d=\"M30 0C22.0435 0 14.4129 3.01606 8 8 0 0 0-2.8 3.6 13.8 13.8\"/>`", "var re=/['\"]/g, t='one two three four five six seven eight nine ten';"])
def test_other_code_stays(code: str) -> None:
    page = f"<html><script>{code}</script></html>"
    assert pii_body.clean_body(page.encode()).decode() == page


def test_address_behind_a_hash() -> None:
    page = ('{"path": "#/form/linkedEmail%3D' + "4289f770e9" * 5 + 'jane.muster%40firma.example"}')
    done = pii_body.clean_body(page.encode()).decode()
    assert "muster" not in done and "#/form/linkedEmail" in done
    keep = "<script>var dsn = 'https://" + "9d2f87f07f" * 4 + "@log/2';</script>"
    assert pii_body.clean_body(keep.encode()).decode() == keep
