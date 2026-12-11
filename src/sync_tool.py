from src.config import Config
from src.outlook_automation import launch_outlook, navigate_to_calendar, capture_screenshot
from src.ocr_processor import process_image_with_ocr, parse_outlook_event_from_ocr
from src.gemini_extractor import extract_events_with_gemini, extract_events_with_gemini_fallback
from src.bedrock_extractor import extract_events_with_bedrock, extract_week_with_bedrock
from src.caldav_client import CalDAVClient, map_parsed_event_to_ical
from src.models.calendar_data import ParsedEvent
from src.utils.logger import setup_logging, log_pushbullet_attempt
from src.lib.pushbullet_notify import send_pushbullet_notification
import json
import time
from typing import Callable, TypeVar
import logging
import urllib3
import uuid
import os

logger = setup_logging()
urllib3.disable_warnings()

R = TypeVar("R")


def _retry(func: Callable[[], R], retries=3, delay=5) -> R:
    """
    Retry a function up to 'retries' times with a delay between attempts.
    Args:
        func: Callable to execute
        retries: Number of attempts
        delay: Seconds to wait between attempts
    Returns:
        Result of func()
    Raises:
        Exception from func() if all retries fail
    """
    for i in range(retries):
        try:
            return func()
        except Exception as e:
            logger.warning(f"Attempt {i+1}/{retries} failed: {e}")
            if i < retries - 1:
                time.sleep(delay)
            else:
                raise  # Re-raise the exception on the last attempt
    raise RuntimeError("Function did not return a value after retries.")  # Should not be reached


def resolve_conflict(outlook_event: ParsedEvent, caldav_event_ical: str) -> ParsedEvent:
    """
    Resolve a conflict between Outlook and CalDAV events.
    Args:
        outlook_event: ParsedEvent from Outlook
        caldav_event_ical: iCalendar string from CalDAV
    Returns:
        ParsedEvent to use (Outlook always wins per requirements)
    """
    # As per requirements, Outlook always wins in conflict resolution.
    return outlook_event


def sync_outlook_to_caldav(
    config_filepath: str,
    current_date: str,
    notification_func=send_pushbullet_notification,
    dry_run: bool = False,
) -> bool:
    """
    Orchestrate the synchronization of Outlook calendar events to CalDAV.
    Args:
        config_filepath: Path to config JSON file
        current_date: Date string (YYYY-MM-DD) for which to sync events
    Returns:
        True if sync is successful, False otherwise
    """
    notification_sent = False

    def send_notification_once(api_key, message, title):
        nonlocal notification_sent
        if api_key and not notification_sent:
            result = notification_func(api_key, message, title)
            log_pushbullet_attempt(message, str(result))
            notification_sent = True
        return notification_sent

    try:
        # 1. Load configuration
        config = Config.load_from_file(config_filepath)
        logger.setLevel(config.log_level.upper())
        logger.info("Configuration loaded successfully.")

        # 2. Initialize CalDAV client
        logger.info("Initializing CalDAV client...")
        caldav_client = CalDAVClient(
            config.caldav_url,
            config.caldav_username,
            config.caldav_password,
            getattr(config, "verify_ssl", True),
        )
        logger.info("CalDAV client initialized.")

        # 4. Launch Outlook and navigate to calendar
        logger.info("Launching Outlook...")
        if not _retry(launch_outlook, retries=3, delay=5):
            logger.error("Failed to launch Outlook after multiple retries.")
            send_notification_once(
                getattr(config, "pushbullet_api_key", None),
                "Outlook to CalDAV sync failed: Could not launch Outlook",
                "Calendar Sync",
            )
            return False
        # TEMPORARILY DISABLED: Navigation to calendar (requires accessibility permissions)
        # User should manually ensure Outlook is in calendar view (Work Week + List view) before running
        # if not _retry(navigate_to_calendar, retries=3, delay=5):
        #     logger.error("Failed to navigate to Outlook calendar after multiple retries.")
        #     send_notification_once(
        #         getattr(config, "pushbullet_api_key", None),
        #         "Outlook to CalDAV sync failed: Could not navigate to calendar",
        #         "Calendar Sync",
        #     )
        #     return False
        logger.info("Outlook launched. Please ensure Outlook is in Calendar view (Work Week + List view).")
        time.sleep(3)  # Give user a moment to manually switch to calendar view if needed

        # 5. Capture screenshot
        screenshot_path = "outlook_calendar_screenshot.png"
        cropped_path = "outlook_calendar_screenshot_cropped.png"
        logger.info(f"Capturing screenshot to {screenshot_path}...")
        if not _retry(lambda: capture_screenshot(screenshot_path), retries=3, delay=5):
            logger.error("Failed to capture screenshot after multiple retries.")
            send_notification_once(
                getattr(config, "pushbullet_api_key", None),
                "Outlook to CalDAV sync failed: Could not capture screenshot",
                "Calendar Sync",
            )
            return False
        logger.info(f"Screenshot captured. Raw: {screenshot_path}, Cropped: {cropped_path}")

        # 6. Process cropped screenshot with vision model or OCR
        use_bedrock = getattr(config, "use_bedrock_vision", False)
        use_gemini = getattr(config, "use_gemini_vision", False)
        gemini_api_key = getattr(config, "gemini_api_key", None)

        if use_bedrock:
            logger.info("Processing cropped screenshot with Claude on Bedrock...")
            try:
                parsed_events = extract_events_with_bedrock(
                    cropped_path,
                    model_id=getattr(config, "bedrock_model_id", None),
                    region=getattr(config, "bedrock_region", None),
                )
            except Exception as e:
                logger.warning(f"Bedrock extraction failed, falling back to OCR: {e}")
                parsed_events = process_image_with_ocr(cropped_path)
        elif use_gemini and gemini_api_key:
            logger.info("Processing cropped screenshot with Gemini Vision API...")
            try:
                parsed_events = extract_events_with_gemini(cropped_path, gemini_api_key)
            except Exception as e:
                logger.warning(f"Gemini extraction failed, falling back to OCR: {e}")
                logger.info("Processing cropped screenshot with OCR...")
                parsed_events = process_image_with_ocr(cropped_path)
        else:
            logger.info("Processing cropped screenshot with OCR...")
            parsed_events = process_image_with_ocr(cropped_path)
            
        # Log each event for manual validation
        logger.debug("Parsed events from OCR:")
        for idx, event in enumerate(parsed_events, 1):
            logger.debug(f"Event {idx}: {event}")

        if not parsed_events:
            logger.info("No valid calendar events found in OCR output.")
            send_notification_once(
                getattr(config, "pushbullet_api_key", None),
                "Outlook to CalDAV synced successfully, 0 events created",
                "Calendar Sync",
            )
            return True  # No event to sync, consider it a success
        logger.info(f"Parsed {len(parsed_events)} event(s) from OCR output.")

        # 3. Fetch and delete only future existing CalDAV events
        logger.info("Fetching existing CalDAV events...")
        existing_caldav_events = _retry(caldav_client.get_events, retries=3, delay=5)
        assert existing_caldav_events is not None  # Explicit assertion for linter
        logger.info(f"Fetched {len(existing_caldav_events)} existing CalDAV events.")

        # Delete only future events before syncing new ones, unless dry_run
        deleted_ics_dir = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "ics_deleted"
        )
        os.makedirs(deleted_ics_dir, exist_ok=True)
        
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        
        for uid, event_obj in existing_caldav_events.items():
            # Extract event end time to determine if it's a future event
            try:
                # Get the VEVENT component from the event
                if hasattr(event_obj, 'icalendar_component'):
                    vevent = event_obj.icalendar_component
                elif hasattr(event_obj, 'instance') and hasattr(event_obj.instance, 'vevent'):
                    vevent = event_obj.instance.vevent
                else:
                    # Parse the ICS data to get the event end time
                    from icalendar import Calendar
                    if hasattr(event_obj, "data"):
                        ics_data = event_obj.data
                    elif hasattr(event_obj, "icalendar"):
                        ics_data = event_obj.icalendar()
                    else:
                        ics_data = str(event_obj)
                    cal = Calendar.from_ical(ics_data)
                    vevent = None
                    for component in cal.walk():
                        if component.name == "VEVENT":
                            vevent = component
                            break
                
                if vevent is None:
                    logger.warning(f"Could not parse VEVENT for {uid}, skipping deletion check.")
                    continue
                
                # Get DTEND or calculate from DTSTART + DURATION
                dtend = vevent.get('dtend')
                if dtend:
                    event_end = dtend.dt
                else:
                    dtstart = vevent.get('dtstart')
                    duration = vevent.get('duration')
                    if dtstart and duration:
                        event_end = dtstart.dt + duration.dt
                    elif dtstart:
                        # All-day event or event with no end time
                        event_end = dtstart.dt
                    else:
                        logger.warning(f"Could not determine end time for {uid}, skipping deletion check.")
                        continue
                
                # Ensure event_end is timezone-aware for comparison
                if hasattr(event_end, 'tzinfo'):
                    if event_end.tzinfo is None:
                        # Assume local timezone if naive
                        from datetime import datetime as dt
                        event_end = event_end.replace(tzinfo=timezone.utc)
                    # Convert to UTC for comparison
                    event_end_utc = event_end.astimezone(timezone.utc) if hasattr(event_end, 'astimezone') else event_end
                else:
                    # It's a date object, consider it as end of day UTC
                    from datetime import datetime as dt
                    event_end_utc = dt.combine(event_end, dt.max.time()).replace(tzinfo=timezone.utc)
                
                # Skip deletion if event has already ended
                if event_end_utc < now:
                    logger.info(f"Skipping past event {uid} (ended: {event_end_utc})")
                    continue
                    
            except Exception as e:
                logger.warning(f"Error checking event end time for {uid}: {e}. Will delete to be safe.")
            
            # Ensure uid is a string for filename extraction
            uid_str = str(uid)
            if "/" in uid_str:
                event_filename = uid_str.rstrip("/").split("/")[-1]
            else:
                event_filename = uid_str
            ics_filename = f"deleted_{event_filename}"
            ics_path = os.path.join(deleted_ics_dir, ics_filename)
            # Extract ICS string from caldav.Event object
            if hasattr(event_obj, "data"):
                ics_data = event_obj.data
            elif hasattr(event_obj, "icalendar"):
                ics_data = event_obj.icalendar()
            else:
                ics_data = str(event_obj)
            try:
                with open(ics_path, "w", encoding="utf-8") as f:
                    f.write(ics_data)
                logger.info(f"Backed up deleted event to ICS: {ics_path}")
            except Exception as e:
                logger.error(f"Failed to back up ICS file {ics_path}: {e}")

            if dry_run:
                logger.info(f"[DRY RUN] Would delete CalDAV event: {uid}")
            else:
                logger.info(f"Deleting CalDAV event: {uid}")
                del_success = _retry(lambda: caldav_client.delete_event(uid), retries=3, delay=5)
                if del_success:
                    logger.info(f"Event {uid} deleted successfully.")
                else:
                    logger.error(f"Failed to delete event {uid}.")
                    logger.critical("Aborting sync due to failed event deletion.")
                    send_notification_once(
                        getattr(config, "pushbullet_api_key", None),
                        f"Outlook to CalDAV sync failed: Could not delete event {uid}",
                        "Calendar Sync",
                    )
                    return False

        # 7. Sync all parsed events
        ics_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ics_create")
        os.makedirs(ics_dir, exist_ok=True)
        all_success = True
        for parsed_event in parsed_events:
            # Generate ICS data and UID inside map_parsed_event_to_ical
            ical_data, event_uid = map_parsed_event_to_ical(parsed_event)
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    f"iCalendar payload to be sent for {parsed_event.title} (UID: {event_uid}):\n{ical_data}"
                )

            # Write ICS file to disk before creating event
            ics_filename = f"{event_uid}.ics"
            ics_path = os.path.join(ics_dir, ics_filename)
            try:
                with open(ics_path, "w", encoding="utf-8") as f:
                    f.write(ical_data)
                logger.debug(f"ICS file written: {ics_path}")
            except Exception as e:
                logger.error(f"Failed to write ICS file {ics_path}: {e}")

            if dry_run:
                logger.info(
                    f"[DRY RUN] Would create CalDAV event for Outlook event: {parsed_event.title} (UID: {event_uid})"
                )
            else:
                logger.info(
                    f"Creating CalDAV event for Outlook event: {parsed_event.title} (UID: {event_uid})"
                )
                put_success = _retry(
                    lambda: caldav_client.put_event(event_uid, ical_data), retries=3, delay=5
                )
                if not put_success:
                    logger.error(f"Failed to PUT event '{parsed_event.title}'.")
                    all_success = False
        # Send notification after sync attempt
        if dry_run:
            logger.info(
                f"[DRY RUN] Completed dry run. No events were deleted or created. {len(parsed_events)} events would have been created. ICS files written to {ics_dir}."
            )
            return True
        if all_success:
            send_notification_once(
                getattr(config, "pushbullet_api_key", None),
                f"Outlook to CalDAV synced successfully, {len(parsed_events)} events created",
                "Calendar Sync",
            )
        else:
            send_notification_once(
                getattr(config, "pushbullet_api_key", None),
                "Outlook to CalDAV sync failed: One or more events could not be created.",
                "Calendar Sync",
            )
        return all_success

    except FileNotFoundError as e:
        logger.error(f"Configuration or image file error: {e}")
        try:
            config = Config.load_from_file(config_filepath)
            api_key = getattr(config, "pushbullet_api_key", None)
        except Exception:
            api_key = None
        notification_func(api_key, f"Outlook to CalDAV sync failed: {e}", "Calendar Sync")
        return False
    except ValueError as e:
        logger.error(f"Configuration or parsing error: {e}")
        try:
            config = Config.load_from_file(config_filepath)
            api_key = getattr(config, "pushbullet_api_key", None)
        except Exception:
            api_key = None
        notification_func(api_key, f"Outlook to CalDAV sync failed: {e}", "Calendar Sync")
        return False
    except RuntimeError as e:
        logger.error(f"Runtime error during sync: {e}")
        try:
            config = Config.load_from_file(config_filepath)
            api_key = getattr(config, "pushbullet_api_key", None)
        except Exception:
            api_key = None
        notification_func(api_key, f"Outlook to CalDAV sync failed: {e}", "Calendar Sync")
        return False
    except Exception as e:
        logger.critical(f"An unexpected error occurred: {e}", exc_info=True)
        try:
            config = Config.load_from_file(config_filepath)
            api_key = getattr(config, "pushbullet_api_key", None)
        except Exception:
            api_key = None
        notification_func(api_key, f"Outlook to CalDAV sync failed: {e}", "Calendar Sync")
        return False


# ---------------------------------------------------------------------------
# Parse-only mode (--images): the pgemac agent drives Outlook and hands us captures.
# ---------------------------------------------------------------------------
from datetime import date as _date, datetime as _dt, time as _time, timezone as _tz
from zoneinfo import ZoneInfo as _ZoneInfo
from datetime import timedelta


def _event_bounds_utc(event_obj):
    """(start_utc, end_utc, start_day, uid) of a caldav event object, or None if unreadable.

    Date-only (all-day) values are calendar days in America/New_York, not UTC instants, and
    an all-day DTEND is exclusive (RFC 5545). start_day is the ET calendar day it starts on.
    """
    from icalendar import Calendar
    et = _ZoneInfo("America/New_York")
    data = getattr(event_obj, "data", None) or str(event_obj)
    try:
        vevent = next(c for c in Calendar.from_ical(data).walk() if c.name == "VEVENT")
    except Exception:
        return None
    dtstart, dtend = vevent.get("dtstart"), vevent.get("dtend")
    if dtstart is None:
        return None

    def instant(v):
        if isinstance(v, _dt):
            return (v if v.tzinfo else v.replace(tzinfo=_tz.utc)).astimezone(_tz.utc)
        return _dt.combine(v, _time.min).replace(tzinfo=et).astimezone(_tz.utc)   # ET midnight

    s0 = dtstart.dt
    start = instant(s0)
    start_day = s0.astimezone(et).date() if isinstance(s0, _dt) and s0.tzinfo else (
        s0.date() if isinstance(s0, _dt) else s0)
    if dtend is not None:
        end = instant(dtend.dt)                     # exclusive for DATE values: ET midnight
    elif vevent.get("duration") is not None:
        end = start + vevent.get("duration").dt
    elif not isinstance(s0, _dt):
        end = instant(s0 + timedelta(days=1))       # all-day with no DTEND: one day
    else:
        end = start
    return start, end, start_day, str(vevent.get("uid") or "")


def _prepare_image(spec: str, workdir: str) -> str:
    """'a.png' -> 'a.png'; 'a.png+b.png' (one week scrolled) -> a stitched PNG in workdir."""
    parts = spec.split("+")
    if len(parts) == 1:
        return parts[0]
    from src.stitch import stitch_vertical
    dst = os.path.join(workdir, "stitched_" + os.path.basename(parts[0]))
    stitch_vertical(parts, dst)
    return dst


_TIME_RE = None


def _norm_local(s: str):
    """'2026-11-25T9:00:00' / '…T24:00:00' → naive datetime (24:00 → 23:59); None if unreadable."""
    import re
    global _TIME_RE
    _TIME_RE = _TIME_RE or re.compile(r"^(\d{4}-\d{2}-\d{2})T(\d{1,2}):(\d{2})(?::(\d{2}))?$")
    m = _TIME_RE.match(str(s or "").strip())
    if not m:
        return None
    h, mi = int(m.group(2)), int(m.group(3))
    if (h, mi) == (24, 0):
        h, mi = 23, 59
    if h > 23 or mi > 59:
        return None
    try:
        return _dt.fromisoformat(f"{m.group(1)}T{h:02d}:{mi:02d}:00")
    except ValueError:
        return None


RETRY_DELAY_S = 5


def _stable_uid(title: str, start: str) -> str:
    """Same Outlook event → same CalDAV resource, so a retried PUT can't make a copy."""
    import hashlib
    return hashlib.sha1(f"{title.strip()}|{start}".encode()).hexdigest()[:12]


def sync_from_images(config_filepath: str, images: list, dry_run: bool = False,
                     extractor=None, client_factory=None, now=None, archive_dir=None,
                     expect_weeks=None) -> dict:
    """
    Sync Outlook week captures to CalDAV. Every capture must prove which week it shows
    (WeekExtraction.range_*); nothing is deleted or created unless ALL captures do.
    Deletion is limited to future events whose start date falls inside a proven range.
    Returns the --json-result dict.
    """
    import tempfile
    extractor = extractor or extract_week_with_bedrock
    config = Config.load_from_file(config_filepath)
    raw = []
    with tempfile.TemporaryDirectory() as work:
        for i, spec in enumerate(images):
            try:
                wk = extractor(_prepare_image(spec, work),
                               model_id=getattr(config, "bedrock_model_id", None),
                               region=getattr(config, "bedrock_region", None))
            except Exception as e:   # no OCR fallback here: OCR was replaced for being flaky
                return _empty_result("images", f"week {i}: extraction failed: {e}")
            raw.append((wk.range_start, wk.range_end, list(wk.events)))
    return _sync_weeks(config, raw, "images", dry_run=dry_run, client_factory=client_factory,
                       now=now, archive_dir=archive_dir, expect_weeks=expect_weeks)


def load_events_file(events_path: str) -> list:
    """The agent's --events JSON → [(range_start, range_end, [ParsedEvent])]. Cancelled events
    are kept (flagged) so the core can count them; unknown keys are ignored."""
    with open(events_path, encoding="utf-8") as f:
        data = json.load(f)
    raw = []
    for wk in data.get("weeks", []):
        rng = wk.get("range") or [None, None]
        try:
            rs, re_ = _date.fromisoformat(rng[0]), _date.fromisoformat(rng[1])
        except (TypeError, ValueError):
            rs = re_ = None
        evs = []
        for e in wk.get("events", []):
            pe = ParsedEvent(start_datetime=str(e.get("start") or ""), end_datetime=str(e.get("end") or ""),
                             title=str(e.get("title") or "").strip(), location=e.get("location") or None,
                             description=e.get("description") or None, url=e.get("url") or None,
                             all_day=bool(e.get("all_day")))
            pe.cancelled = bool(e.get("cancelled"))
            evs.append(pe)
        raw.append((rs, re_, evs))
    return raw


def sync_from_events(config_filepath: str, events_path: str, dry_run: bool = False,
                     client_factory=None, now=None, archive_dir=None, expect_weeks=None,
                     compare_images=None, extractor=None) -> dict:
    """Sync the agent's Accessibility read of Outlook (--events) with the same rails as images.
    With compare_images (shadow check), also read those captures with Bedrock and add a
    `diff` to the result. The diff never changes what is written."""
    config = Config.load_from_file(config_filepath)
    try:
        raw = load_events_file(events_path)
    except (OSError, ValueError) as e:
        return _empty_result("events", f"could not read events file: {e}")
    result = _sync_weeks(config, raw, "events", dry_run=dry_run, client_factory=client_factory,
                         now=now, archive_dir=archive_dir, expect_weeks=expect_weeks)
    if compare_images:
        result["diff"] = _compare_with_images(config, [evs for _, _, evs in raw], compare_images,
                                              extractor or extract_week_with_bedrock)
    return result


def _compare_with_images(config, events_weeks, images, extractor) -> dict:
    import tempfile
    image_weeks = []
    try:
        with tempfile.TemporaryDirectory() as work:
            for spec in images:
                wk = extractor(_prepare_image(spec, work),
                               model_id=getattr(config, "bedrock_model_id", None),
                               region=getattr(config, "bedrock_region", None))
                image_weeks.append(list(wk.events))
    except Exception as e:
        logger.warning(f"shadow check: image extraction failed: {e}")
        return {"error": f"{type(e).__name__}: {e}"[:200]}
    d = shadow_diff(events_weeks, image_weeks)
    for line in d["details"]:
        logger.info(f"shadow check: {line}")
    return d


def shadow_diff(events_weeks: list, image_weeks: list) -> dict:
    """Compare two readers' events. Key = casefolded, whitespace-collapsed title + start date;
    within a key, events pair up in time order. Cancelled events are left out on both sides."""
    import re

    def norm_title(t):
        return re.sub(r"\s+", " ", (t or "").strip()).casefold()

    def group(weeks):
        g = {}
        for evs in weeks:
            for ev in evs:
                if getattr(ev, "cancelled", False) or norm_title(ev.title).startswith("canceled:"):
                    continue
                st, en = _norm_local(ev.start_datetime), _norm_local(ev.end_datetime)
                if st is None:
                    continue
                if en is not None and st.time() == _time.min and en.time() == _time(23, 59) and en.date() == st.date():
                    en = _dt.combine(st.date() + timedelta(days=1), _time.min)   # all-day, Bedrock's form
                g.setdefault((norm_title(ev.title), st.date()), []).append((st, en, ev.title))
        return {k: sorted(v, key=lambda x: (x[0], x[1] or x[0])) for k, v in g.items()}

    a, b = group(events_weeks), group(image_weeks)
    # Outlook's list cuts long titles ("… Request En..."), and Bedrock reads them as shown: match a
    # truncated image title to the one full title on that day that it is a prefix of.
    for key in [k for k in b if k[0].endswith(("...", "…")) and k not in a]:
        prefix = key[0].rstrip(".…").rstrip()
        full = [k for k in a if k[1] == key[1] and k[0].startswith(prefix)]
        if len(full) == 1:
            b.setdefault(full[0], []).extend(b.pop(key))
            b[full[0]].sort(key=lambda x: (x[0], x[1] or x[0]))
    out = {"only_events": 0, "only_images": 0, "time_mismatch": 0, "details": []}
    for key in sorted(set(a) | set(b), key=lambda k: (k[1], k[0])):
        xa, xb = a.get(key, []), b.get(key, [])
        for (sa, ea, ta), (sb, eb, _) in zip(xa, xb):
            if (sa, ea) != (sb, eb):
                out["time_mismatch"] += 1
                out["details"].append(f"time_mismatch: {ta} events {sa.isoformat()}-{ea and ea.time()} "
                                      f"images {sb.isoformat()}-{eb and eb.time()}")
        for st, _, t in xa[len(xb):]:
            out["only_events"] += 1
            out["details"].append(f"only_events: {t} {st.isoformat()}")
        for st, _, t in xb[len(xa):]:
            out["only_images"] += 1
            out["details"].append(f"only_images: {t} {st.isoformat()}")
    return out


def _empty_result(source, error=None):
    return {"ok": False, "created": 0, "deleted": 0, "unchanged": 0, "cancelled": 0,
            "per_image": [], "ranges": [], "error": error, "source": source}


def _same_event(obj, ical: str) -> bool:
    """True when the CalDAV copy already has this SUMMARY, times, DESCRIPTION and URL."""
    from icalendar import Calendar

    def key(text):
        ve = next(c for c in Calendar.from_ical(text).walk() if c.name == "VEVENT")
        return tuple(ve.get(k).to_ical() if ve.get(k) is not None else None
                     for k in ("summary", "dtstart", "dtend", "description", "url", "location")) + \
            (str(ve["dtstart"].params.get("TZID", "")) if ve.get("dtstart") is not None else "",)
    try:
        return key(getattr(obj, "data", None) or str(obj)) == key(ical)
    except Exception:
        return False


def _sync_weeks(config, raw_weeks, source, dry_run=False, client_factory=None, now=None,
                archive_dir=None, expect_weeks=None) -> dict:
    """
    The shared sync core. raw_weeks = [(range_start, range_end, [ParsedEvent])], one per week.
    Every week must prove its range; nothing is deleted or created unless ALL weeks do.
    Uploads first (stable UIDs; unchanged copies are skipped), then deletes future events in
    the proven ranges that weren't just written. Events flagged .cancelled are not written.
    """
    client_factory = client_factory or CalDAVClient
    now = now or _dt.now(_tz.utc)
    archive_dir = archive_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ics_deleted")
    result = _empty_result(source)
    if expect_weeks is not None and len(expect_weeks) != len(raw_weeks):
        result["error"] = f"expected {len(expect_weeks)} weeks, got {len(raw_weeks)}; not syncing"
        return result

    weeks = []
    for i, (rs, re_, events) in enumerate(raw_weeks):
        if rs is None or re_ is None:
            result["error"] = f"week {i}: could not read the week's date range; not syncing"
            return result
        if (re_ - rs).days > 6:
            result["error"] = f"week {i}: implausible range {rs}..{re_}; not syncing"
            return result
        if expect_weeks is not None:
            monday = expect_weeks[i]
            if rs != monday or (re_ - monday).days > 6:
                result["error"] = (f"week {i}: capture shows {rs}..{re_}, "
                                   f"expected the week of {monday}; not syncing")
                return result
        kept = []
        for ev in events:
            st, en = _norm_local(ev.start_datetime), _norm_local(ev.end_datetime)
            if st is None or en is None or en <= st:
                result["error"] = f"week {i}: unreadable event times ({ev.start_datetime} - {ev.end_datetime}); not syncing"
                return result
            ev.start_datetime, ev.end_datetime = st.isoformat(), en.isoformat()
            if rs <= st.date() <= re_:
                kept.append(ev)
            else:
                logger.warning(f"week {i}: dropping event dated {st.date()} outside {rs}..{re_}")
        weeks.append((rs, re_, kept))

    for a in range(len(weeks)):
        for b in range(a + 1, len(weeks)):
            if weeks[a][0] <= weeks[b][1] and weeks[b][0] <= weeks[a][1]:
                result["error"] = f"weeks {a} and {b} overlap; not syncing"
                return result

    # De-dupe by (title, start): stitched captures overlap, and a row may repeat.
    seen = set()
    for idx, (s_, e_, kept) in enumerate(weeks):
        uniq = []
        for ev in kept:
            key = (ev.title.strip(), ev.start_datetime)
            if key not in seen:
                seen.add(key)
                uniq.append(ev)
        weeks[idx] = (s_, e_, uniq)

    result["ranges"] = [[s.isoformat(), e.isoformat()] for s, e, _ in weeks]
    result["per_image"] = [len([ev for ev in k if not getattr(ev, "cancelled", False)]) for _, _, k in weeks]

    # Build every event before touching CalDAV, so nothing can fail between delete and create.
    et = _ZoneInfo("America/New_York")
    to_create = []
    for _, _, kept in weeks:
        for ev in kept:
            if getattr(ev, "cancelled", False):
                result["cancelled"] += 1
                continue   # not written, so the delete pass removes any old copy
            if _dt.fromisoformat(ev.end_datetime).replace(tzinfo=et) <= now:
                continue   # already ended: kept on CalDAV (never deleted), so re-creating would duplicate it
            uid = _stable_uid(ev.title, ev.start_datetime)
            ical, uid = map_parsed_event_to_ical(ev, uid=uid)
            to_create.append((ev, ical, uid))

    client = client_factory(config.caldav_url, config.caldav_username, config.caldav_password,
                            getattr(config, "verify_ssl", True))
    existing = _retry(client.get_events, retries=3, delay=RETRY_DELAY_S)
    by_uid = {}
    for url, obj in existing.items():
        b = _event_bounds_utc(obj)
        if b is not None and b[3]:
            by_uid[b[3]] = obj

    # 1) Upload first. UIDs are stable, so a PUT overwrites the existing copy of the same
    #    event; if an upload fails, nothing has been deleted yet and the old events stay.
    new_uids = set()
    for ev, ical, uid in to_create:
        new_uids.add(uid)
        if uid in by_uid and _same_event(by_uid[uid], ical):
            result["unchanged"] += 1
            continue
        if dry_run:
            logger.info(f"[DRY RUN] Would create {uid}")
        else:
            try:
                _retry(lambda: client.put_event(uid, ical), retries=3, delay=RETRY_DELAY_S)
            except Exception as e:
                result["error"] = f"could not create event {uid}: {e}"
                return result
        result["created"] += 1

    # 2) Then delete future events in the synced weeks that weren't just (re)written.
    os.makedirs(archive_dir, exist_ok=True)
    for url, obj in existing.items():
        b = _event_bounds_utc(obj)
        if b is None:
            continue   # unreadable: never delete what we can't place in a range
        start, end, start_day, uid = b
        if end <= now or uid in new_uids:
            continue
        if not any(s <= start_day <= e for s, e, _ in weeks):
            continue
        name = str(url).rstrip("/").split("/")[-1]
        try:
            with open(os.path.join(archive_dir, f"deleted_{name}"), "w", encoding="utf-8") as f:
                f.write(getattr(obj, "data", "") or "")
        except OSError as e:
            logger.error(f"Failed to back up {name}: {e}")
        if dry_run:
            logger.info(f"[DRY RUN] Would delete {url}")
        else:
            try:
                _retry(lambda: client.delete_event(url), retries=3, delay=RETRY_DELAY_S)
            except Exception as e:
                result["error"] = f"could not delete {name}: {e}"
                return result
        result["deleted"] += 1

    result["ok"] = True
    return result
