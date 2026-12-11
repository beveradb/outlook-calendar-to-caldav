"""Shadow check: the events reader against the Bedrock screenshot reader (counts + log lines)."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../")))

from src.models.calendar_data import ParsedEvent, WeekExtraction
from src.sync_tool import shadow_diff, sync_from_events
from tests.unit.test_events_mode import W0, W1, evj, write
from tests.unit.test_images_mode import NOW, cfg, factory, fake_extractor  # noqa: F401


def pe(day, title="Standup", start="12:15", end="12:30", cancelled=False):
    e = ParsedEvent(f"{day}T{start}:00", f"{day}T{end}:00", title)
    e.cancelled = cancelled
    return e


def test_identical_sets_zero_diff():
    a = [[pe("2026-11-24"), pe("2026-11-25", "Review", "14:00", "15:00")]]
    b = [[pe("2026-11-24"), pe("2026-11-25", "Review", "14:00", "15:00")]]
    d = shadow_diff(a, b)
    assert (d["only_events"], d["only_images"], d["time_mismatch"]) == (0, 0, 0)
    assert d["details"] == []


def test_missing_and_extra_counted():
    d = shadow_diff([[pe("2026-11-24"), pe("2026-11-25", "Lunch")]], [[pe("2026-11-24"), pe("2026-11-26", "Gym")]])
    assert d["only_events"] == 1 and d["only_images"] == 1
    assert "only_images: Gym 2026-11-26T12:15:00" in d["details"]


def test_time_mismatch_counted():
    d = shadow_diff([[pe("2026-11-24", start="12:15")]], [[pe("2026-11-24", start="12:45", end="13:00")]])
    assert d["time_mismatch"] == 1 and d["only_events"] == 0 and d["only_images"] == 0


def test_title_whitespace_case_insensitive():
    d = shadow_diff([[pe("2026-11-24", "SHIELD:  WOR")]], [[pe("2026-11-24", "shield: wor")]])
    assert (d["only_events"], d["only_images"], d["time_mismatch"]) == (0, 0, 0)


def test_cancelled_left_out_both_sides():
    d = shadow_diff([[pe("2026-11-24", "Canceled: X", cancelled=True)]], [[]])
    assert (d["only_events"], d["only_images"]) == (0, 0)


def test_extractor_failure_is_diff_error_not_sync_failure(cfg, tmp_path):
    r = sync_from_events(cfg, write(tmp_path, [(W0, [evj("2026-11-24")]), (W1, [])]),
                         client_factory=factory(), now=NOW, archive_dir=str(tmp_path / "a"),
                         expect_weeks=[date(2026, 11, 23), date(2026, 11, 30)],
                         compare_images=["w0.png", "w1.png"], extractor=fake_extractor([RuntimeError("boom")]))
    assert r["ok"] is True and "boom" in r["diff"]["error"]


def test_compare_images_adds_diff(cfg, tmp_path):
    r = sync_from_events(cfg, write(tmp_path, [(W0, [evj("2026-11-24")]), (W1, [])]),
                         client_factory=factory(), now=NOW, archive_dir=str(tmp_path / "a"),
                         compare_images=["w0.png", "w1.png"],
                         extractor=fake_extractor([WeekExtraction(date(2026, 11, 23), date(2026, 11, 27), []),
                                                   WeekExtraction(date(2026, 11, 30), date(2026, 12, 4), [])]))
    assert r["ok"] is True and r["diff"]["only_events"] == 1
