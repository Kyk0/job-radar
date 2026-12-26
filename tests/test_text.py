"""Normalisation: country, level, contact removal, dates, hashes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from jobradar import text as T
from jobradar.parsers.base import ParsedJob, parse_date
from jobradar.pipeline.normalize import salary_period, to_row

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
LONG = "We build reliable data pipelines for our customers in the energy market. " * 5


@pytest.mark.parametrize(("location", "country"), [
    ("Berlin, Germany", "DE"), ("Austin, TX", "US"), ("Vilnius", "LT"), ("Rīga, Latvija", "LV"),
    ("Tallinn, Eesti", "EE"), ("Remote - United Kingdom", "GB"), ("Atlanta, Georgia", "US"),
    ("Tbilisi, Georgia", "GE"), ("Toronto, ON", "CA"), ("US Remote", "US"),
    ("Berlin; Paris", "DE"), ("Remote", None), ("", None), (None, None),
])
def test_country(location: str | None, country: str | None) -> None:
    assert T.detect_country(location) == country


@pytest.mark.parametrize(("value", "code"), [
    ("uk", "GB"), ("DEU", "DE"), ("Lietuva", "LT"), ("XX", None), ("nowhere", None), (None, None)])
def test_country_code(value: str | None, code: str | None) -> None:
    assert T.country_code(value) == code


@pytest.mark.parametrize(("title", "level"), [
    ("Senior Data Engineer", "senior"), ("Data Engineer", None), ("Junior QA", "junior"),
    ("Head of Data", "director"), ("Internship Marketing", "intern"), ("Lead Developer", "lead"),
    ("Vyresnysis programuotojas", "senior"), ("International Sales", None),
])
def test_level(title: str, level: str | None) -> None:
    assert T.detect_level(title) == level


@pytest.mark.parametrize("contact", [
    "jane.doe@example.com", "jane.doe (at) example.com", "+370 612 34567", "+49 (0)30 1234567",
    "(555) 010-1234", "Tel.: 8 612 34567", "tlf. 01 23 45 67", "på 012-345 67 89",
    "Whatsapp: 0123 45678901", "au 012/345 678", "unter 012 34567 890", "ring til mig på 0123 4567",
])
def test_contact_data_is_removed(contact: str) -> None:
    out = T.scrub_pii(f"Questions? {contact}. Apply now")
    assert "removed]" in out and "Apply now" in out
    assert not any(c.isdigit() for c in out) and "@" not in out and "jane" not in out


@pytest.mark.parametrize("text", [
    "Contact person: Jane Doe", "Hi, I'm Jane Doe, Head of Support",
    "daglig leder Jane Doe tlf. 01 23 45 67", "Jane Doe, jane@example.com"])
def test_labelled_names_are_removed(text: str) -> None:
    assert "Doe" not in T.scrub_pii(text)


@pytest.mark.parametrize("text", [
    "Salary 45000-60000 EUR", "Founded in 1998, 2000 people", "Applications on 01/02/2027 only",
    "Shift from 0630-2215", "Order id 123456789012", "Reg. No 40003816496", "24/7 support, ISO 27001:2022"])
def test_other_numbers_stay(text: str) -> None:
    assert T.scrub_pii(text) == text


def test_scrub_is_stable() -> None:
    once = T.scrub_pii("Jane Doe, tel. +370 612 34567, jane@example.com or 555-010-1234")
    assert T.scrub_pii(once) == once


def test_html_to_text() -> None:
    html = "<div><p>One&nbsp;two</p><ul><li>A</li><li>B</li></ul><script>x()</script></div>"
    assert T.html_to_text(html) == "One two\n- A\n- B"
    assert T.html_to_text("&lt;p&gt;Escaped&lt;/p&gt;") == "Escaped"
    assert T.html_to_text(None) == ""


def test_titles_and_companies() -> None:
    assert T.norm_title("Data  Engineer (m/w/d)") == T.norm_title("data engineer") == "data engineer"
    assert T.norm_title("C++ Developer") != T.norm_title("C# Developer")
    assert T.norm_company("Žalias UAB") == "zalias"
    assert T.norm_company("AB") == "ab"  # never empty


def test_text_identity() -> None:
    assert T.desc_hash(LONG) == T.desc_hash(LONG.upper().replace(" ", "\n"))
    assert T.desc_hash("Too short to say anything") is None and T.simhash("Too short") is None
    a, b = T.simhash(LONG * 3 + "one"), T.simhash(LONG * 3 + "two")
    other = T.simhash("Night nurse for a small clinic with a friendly team and fair shifts " * 5)
    assert a is not None and b is not None and other is not None
    def distance(x: int, y: int) -> int:
        return ((x ^ y) & (2**64 - 1)).bit_count()
    assert distance(a, b) < 10 < distance(a, other)
    assert -(2**63) <= a < 2**63


def test_dates() -> None:
    assert parse_date("2026-12-01T10:00:00Z") == datetime(2026, 12, 1, 10, tzinfo=UTC)
    assert parse_date(1764590400000) == datetime(2025, 12, 1, 12, tzinfo=UTC)
    assert parse_date("Tue, 01 Dec 2026 10:00:00 +0200") == datetime(2026, 12, 1, 8, tzinfo=UTC)
    assert parse_date("yesterday") is None and parse_date("0001-01-01") is None and parse_date("") is None


def job(**kw: object) -> ParsedJob:
    return ParsedJob(**{"external_id": "1", "url": "http://x.test/1", "title": "Nurse", **kw})  # type: ignore[arg-type]


def test_row_rules() -> None:
    row = to_row(job(salary_min=90, salary_max=50, salary_currency="eur", salary_period="1 HOUR",
                     published_at=NOW + timedelta(days=3)), NOW)
    assert row is not None
    assert (row["salary_min"], row["salary_max"], row["salary_currency"]) == (50, 90, "EUR")
    assert row["salary_period"] == "hour"
    assert row["published_at"] is None  # after the capture: impossible
    assert to_row(job(title="  "), NOW) is None and to_row(job(url=""), NOW) is None


@pytest.mark.parametrize(("raw", "period"), [
    ("1 YEAR", "year"), ("per-year-salary", "year"), ("per-hour-wage", "hour"), ("month", "month"),
    ("bi-week-salary", "two weeks"), ("per-week", "week"), (None, None)])
def test_salary_period(raw: str | None, period: str | None) -> None:
    assert salary_period(raw) == period
