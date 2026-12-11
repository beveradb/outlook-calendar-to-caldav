import pytest
import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../../')))
from src.ocr_processor import ParsedEvent
from src.caldav_client import map_parsed_event_to_ical # This function will be implemented later

def test_map_parsed_event_to_ical_basic_event():
    # This test will initially fail as map_parsed_event_to_ical is not yet implemented
    # and the import is commented out.

    parsed_event = ParsedEvent(
        start_datetime="2025-09-23T10:00:00",
        end_datetime="2025-09-23T11:00:00",
        title="Meeting with John",
        location="Conference Room 3",
        description="Project discussion",
        confidence_score=0.9,
        _ical_timezone="UTC"
    )

    # Property order carries no meaning in iCalendar (and the icalendar library emits its own
    # canonical order), so compare the parsed values rather than the text.
    from icalendar import Calendar
    ical_output, _ = map_parsed_event_to_ical(parsed_event)
    ve = Calendar.from_ical(ical_output).walk("VEVENT")[0]
    assert ve["DTSTART"].to_ical() == b"20250923T100000Z"
    assert ve["DTEND"].to_ical() == b"20250923T110000Z"
    assert str(ve["SUMMARY"]) == "Meeting with John"
    assert str(ve["LOCATION"]) == "Conference Room 3"
    assert str(ve["DESCRIPTION"]) == "Project discussion"


# --- icalendar-library builder (meeting links, 2026-12-10) ---------------------------------
from datetime import date, datetime as _datetime
from icalendar import Calendar
from src.models.calendar_data import ParsedEvent as _PE

URL = "https://teams.microsoft.com/meet/1?p=X"


def _vevent(ev):
    ical, _ = map_parsed_event_to_ical(ev, uid="abc123")
    return ical, Calendar.from_ical(ical).walk("VEVENT")[0]


def test_description_roundtrip_specials():
    desc = "a, b; c\\d\nline2 " + "x" * 200 + " 🎉"
    ical, ve = _vevent(_PE("2026-12-10T16:00:00", "2026-12-10T16:30:00", "Moonshot", description=desc, url=URL))
    assert str(ve["DESCRIPTION"]) == "Join Teams meeting: " + URL + "\n\n" + desc
    assert all(len(line.encode()) <= 75 for line in ical.replace("\r\n", "\n").split("\n"))


def test_url_property():
    _, ve = _vevent(_PE("2026-12-10T16:00:00", "2026-12-10T16:30:00", "Moonshot", url=URL))
    assert str(ve["URL"]) == URL
    assert str(ve["DESCRIPTION"]) == "Join Teams meeting: " + URL


def test_no_url_description_is_body_only():
    _, ve = _vevent(_PE("2026-12-10T16:00:00", "2026-12-10T16:30:00", "Lunch", description="Body"))
    assert str(ve["DESCRIPTION"]) == "Body"
    assert "URL" not in ve


def test_all_day_uses_date_values():
    _, ve = _vevent(_PE("2026-12-24T00:00:00", "2026-12-25T00:00:00", "Holiday", all_day=True))
    assert ve["DTSTART"].dt == date(2026, 12, 24)
    assert ve["DTEND"].dt == date(2026, 12, 25)


def test_existing_timed_mapping_unchanged():
    ical, ve = _vevent(_PE("2026-12-10T16:00:00", "2026-12-10T16:30:00", "Standup", location="Room 1"))
    assert "DTSTART;TZID=America/New_York:20261210T160000" in ical
    assert "DTEND;TZID=America/New_York:20261210T163000" in ical
    assert str(ve["SUMMARY"]) == "Standup" and str(ve["LOCATION"]) == "Room 1"
    assert str(ve["UID"]) == "abc123"
    assert "BEGIN:VTIMEZONE" in ical and "TZID:America/New_York" in ical
    assert "DESCRIPTION" not in ve
