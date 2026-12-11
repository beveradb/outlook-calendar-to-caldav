"""--events mode: the pgemac agent's Accessibility read of Outlook (meeting links design)."""
import json
import os
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../")))

from src.caldav_client import map_parsed_event_to_ical
from src.models.calendar_data import ParsedEvent
from src.sync_tool import _stable_uid, sync_from_events
from tests.unit.test_images_mode import NOW, FakeClient, cfg, factory, ics  # noqa: F401  (cfg is a fixture)

URL = "https://teams.microsoft.com/meet/27?p=X"


def evj(day, title="Standup", start="12:15", end="12:30", **kw):
    d = {"title": title, "start": f"{day}T{start}:00", "end": f"{day}T{end}:00", "all_day": False,
         "cancelled": False, "description": None, "url": None, "location": None}
    d.update(kw)
    return d


def write(tmp_path, weeks):
    p = tmp_path / "events.json"
    p.write_text(json.dumps({"weeks": [{"range": list(r), "events": e} for r, e in weeks]}))
    return str(p)


W0 = ("2026-11-23", "2026-11-27")
W1 = ("2026-11-30", "2026-12-04")


def run(cfg, tmp_path, weeks, existing=None, expect=(date(2026, 11, 23), date(2026, 11, 30)), dry=False):
    return sync_from_events(cfg, write(tmp_path, weeks), dry_run=dry, client_factory=factory(existing),
                            now=NOW, archive_dir=str(tmp_path / "arch"), expect_weeks=list(expect))


def _put_ical(client, uid):
    return client.put_data[uid]


def test_events_mode_creates_with_description_and_url(cfg, tmp_path):
    r = run(cfg, tmp_path, [(W0, [evj("2026-11-24", "Moonshot", "16:00", "16:30", description="Agenda", url=URL)]),
                            (W1, [evj("2026-12-01")])])
    assert r["ok"] is True and r["created"] == 2 and r["source"] == "events"
    assert r["per_image"] == [1, 1]
    c = FakeClient.instances[-1]
    data = c.put_data[_stable_uid("Moonshot", "2026-11-24T16:00:00")]
    assert "URL:" + URL in data
    assert "Join Teams meeting: " + URL in data.replace("\r\n ", "")


def test_events_mode_range_mismatch_aborts(cfg, tmp_path):
    r = run(cfg, tmp_path, [(("2026-11-16", "2026-11-20"), [evj("2026-11-17")]), (W1, [])])
    assert r["ok"] is False and "expected the week of 2026-11-23" in r["error"]
    assert not FakeClient.instances or (not FakeClient.instances[-1].put and not FakeClient.instances[-1].deleted)


def test_cancelled_not_created_and_old_copy_deleted(cfg, tmp_path):
    uid = _stable_uid("Canceled: Review", "2026-11-25T14:00:00")
    existing = {f"https://cal/x/{uid}.ics": ics(uid, datetime(2026, 11, 25, 19, tzinfo=timezone.utc),
                                                datetime(2026, 11, 25, 20, tzinfo=timezone.utc))}
    r = run(cfg, tmp_path, [(W0, [evj("2026-11-25", "Canceled: Review", "14:00", "15:00", cancelled=True)]),
                            (W1, [])], existing=existing)
    assert r["ok"] is True and r["created"] == 0 and r["cancelled"] == 1 and r["deleted"] == 1


def _existing_copy(title, day, start, end, **kw):
    uid = _stable_uid(title, f"{day}T{start}:00")
    pe = ParsedEvent(f"{day}T{start}:00", f"{day}T{end}:00", title,
                     description=kw.get("description"), url=kw.get("url"))
    ical, _ = map_parsed_event_to_ical(pe, uid=uid)
    return uid, {f"https://cal/x/{uid}.ics": ical}


def test_unchanged_event_not_reput(cfg, tmp_path):
    uid, existing = _existing_copy("Moonshot", "2026-11-24", "16:00", "16:30", description="Agenda", url=URL)
    r = run(cfg, tmp_path, [(W0, [evj("2026-11-24", "Moonshot", "16:00", "16:30", description="Agenda", url=URL)]),
                            (W1, [])], existing=existing)
    assert r["ok"] is True and r["unchanged"] == 1 and r["created"] == 0 and r["deleted"] == 0
    assert FakeClient.instances[-1].put == []


def test_changed_description_is_reput(cfg, tmp_path):
    uid, existing = _existing_copy("Moonshot", "2026-11-24", "16:00", "16:30", description="Old", url=URL)
    r = run(cfg, tmp_path, [(W0, [evj("2026-11-24", "Moonshot", "16:00", "16:30", description="New", url=URL)]),
                            (W1, [])], existing=existing)
    assert r["ok"] is True and r["created"] == 1 and r["unchanged"] == 0 and r["deleted"] == 0
    assert FakeClient.instances[-1].put == [uid]


def test_all_day_event_synced_as_date(cfg, tmp_path):
    day = evj("2026-11-26", "Thanksgiving", "00:00", "00:00", all_day=True)
    day["end"] = "2026-11-27T00:00:00"
    r = run(cfg, tmp_path, [(W0, [day]), (W1, [])])
    assert r["ok"] is True and r["created"] == 1
    data = next(iter(FakeClient.instances[-1].put_data.values()))
    assert "DTSTART;VALUE=DATE:20261126" in data


def test_unknown_keys_ignored(cfg, tmp_path):
    r = run(cfg, tmp_path, [(W0, [evj("2026-11-24", response="none", row=3)]), (W1, [])])
    assert r["ok"] is True and r["created"] == 1


def test_changed_location_is_reput(cfg, tmp_path):
    uid = _stable_uid("Review", "2026-11-24T14:00:00")
    pe = ParsedEvent("2026-11-24T14:00:00", "2026-11-24T15:00:00", "Review", location="Room 1")
    ical, _ = map_parsed_event_to_ical(pe, uid=uid)
    r = run(cfg, tmp_path, [(W0, [evj("2026-11-24", "Review", "14:00", "15:00", location="Room 2")]), (W1, [])],
            existing={f"https://cal/x/{uid}.ics": ical})
    assert r["created"] == 1 and r["unchanged"] == 0
