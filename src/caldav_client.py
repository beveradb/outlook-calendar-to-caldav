

from src.ocr_processor import ParsedEvent
from src.interfaces.calendar_repository import ICalendarRepository
import caldav
from caldav import DAVClient


class CalDAVClient(ICalendarRepository):

    def __init__(self, calendar_url: str, username: str, password: str, verify_ssl: bool = True):
        self.calendar_url = calendar_url
        self.username = username
        self.password = password
        self.verify_ssl = verify_ssl
        self.client = DAVClient(
            url=calendar_url,
            username=username,
            password=password,
            ssl_verify_cert=verify_ssl
        )
        # Use the calendar at the specified URL
        self.calendar = caldav.Calendar(
            client=self.client,
            url=calendar_url
        )

    def get_events(self) -> dict[str, caldav.Event]:
        """
        Fetch all events from the configured calendar using the caldav library.
        Returns:
            Dictionary mapping event hrefs to caldav.Event objects.
        """
        events = {}
        for event in self.calendar.events():
            href = event.url
            events[href] = event
        return events

    def delete_event(self, event_url: str) -> bool:
        """
        Delete an event by its full URL. Raises on failure (so callers' retries work).
        """
        self.calendar.event_by_url(event_url).delete()
        return True

    def put_event(self, uid: str, ical_data: str) -> bool:
        """
        Upload an event (the resource name follows its UID, so re-putting is idempotent).
        Raises on failure (so callers' retries work).
        """
        self.calendar.add_event(ical_data)
        return True

def _ny_timezone():
    """Concise VTIMEZONE for America/New_York (US rules since 2007)."""
    from icalendar import Timezone, TimezoneStandard, TimezoneDaylight
    from datetime import datetime, timedelta
    tz = Timezone()
    tz.add("TZID", "America/New_York")
    tz.add("X-LIC-LOCATION", "America/New_York")
    std = TimezoneStandard()
    std.add("DTSTART", datetime(1970, 11, 1, 2, 0, 0))
    std.add("RRULE", {"FREQ": "YEARLY", "BYMONTH": 11, "BYDAY": "1SU"})
    std.add("TZNAME", "EST")
    std.add("TZOFFSETFROM", timedelta(hours=-4))
    std.add("TZOFFSETTO", timedelta(hours=-5))
    day = TimezoneDaylight()
    day.add("DTSTART", datetime(1970, 3, 8, 2, 0, 0))
    day.add("RRULE", {"FREQ": "YEARLY", "BYMONTH": 3, "BYDAY": "2SU"})
    day.add("TZNAME", "EDT")
    day.add("TZOFFSETFROM", timedelta(hours=-5))
    day.add("TZOFFSETTO", timedelta(hours=-4))
    tz.add_component(std)
    tz.add_component(day)
    return tz


def event_description(event: ParsedEvent) -> str | None:
    """DESCRIPTION text: the join link first (when there is one), then the body."""
    parts = []
    if getattr(event, "url", None):
        parts.append(f"Join Teams meeting: {event.url}")
    if event.description:
        parts.append(event.description)
    return "\n\n".join(parts) or None


def map_parsed_event_to_ical(event: ParsedEvent, uid: str = None) -> tuple[str, str]:
    """
    Convert a ParsedEvent to an iCalendar (VCALENDAR) string, built with the `icalendar`
    library so text is escaped and folded per RFC 5545. Returns (iCalendar string, UID).
    Timed events use TZID=America/New_York local times (or UTC when _ical_timezone == "UTC");
    all-day events use DATE values with an exclusive DTEND.
    """
    from datetime import datetime, timezone as dt_timezone
    import uuid
    import pytz
    from icalendar import Calendar, Event, vDatetime, vText

    event_timezone = getattr(event, "_ical_timezone", "America/New_York")
    event_uid = uid or uuid.uuid4().hex[:12]
    now_utc = datetime.now(dt_timezone.utc).replace(microsecond=0)
    start = datetime.strptime(event.start_datetime, "%Y-%m-%dT%H:%M:%S")
    end = datetime.strptime(event.end_datetime, "%Y-%m-%dT%H:%M:%S")

    cal = Calendar()
    cal.add("VERSION", "2.0")
    cal.add("CALSCALE", "GREGORIAN")
    cal.add("PRODID", "-//calendar-sync//EN")
    cal.add("X-WR-TIMEZONE", event_timezone)
    if event_timezone == "America/New_York" and not getattr(event, "all_day", False):
        cal.add_component(_ny_timezone())

    ve = Event()
    ve.add("UID", event_uid)
    ve.add("DTSTAMP", now_utc)
    ve.add("CREATED", now_utc)
    ve.add("LAST-MODIFIED", now_utc)
    ve.add("SEQUENCE", 0)
    ve.add("STATUS", "CONFIRMED")
    ve.add("TRANSP", "OPAQUE")
    if getattr(event, "all_day", False):
        ve.add("DTSTART", start.date())
        ve.add("DTEND", end.date())
    elif event_timezone == "UTC":
        ve.add("DTSTART", pytz.utc.localize(start))
        ve.add("DTEND", pytz.utc.localize(end))
    else:
        # TZID param + naive local value, matching the VTIMEZONE above
        ve.add("DTSTART", vDatetime(start), parameters={"TZID": "America/New_York"})
        ve.add("DTEND", vDatetime(end), parameters={"TZID": "America/New_York"})
    ve.add("SUMMARY", event.title)
    if event.location:
        ve.add("LOCATION", event.location)
    desc = event_description(event)
    if desc:
        ve.add("DESCRIPTION", desc)
    if getattr(event, "url", None):
        ve.add("URL", event.url)
    cal.add_component(ve)
    return cal.to_ical().decode("utf-8"), event_uid
