import time
from datetime import datetime

import pytest

from blackwall import paths, schedule, store, units

NIGHT = {"start": "03:00", "end": "09:00"}
LATE = {"start": "23:00", "end": "07:00"}


def test_windows_including_ones_across_midnight():
    assert schedule.in_window(datetime(2026, 9, 12, 3, 0), NIGHT)
    assert not schedule.in_window(datetime(2026, 9, 12, 9, 0), NIGHT)
    assert schedule.in_window(datetime(2026, 9, 12, 23, 30), LATE) and schedule.in_window(datetime(2026, 9, 12, 6, 59), LATE)
    assert not schedule.in_window(datetime(2026, 9, 12, 12, 0), LATE)
    assert schedule.in_window(datetime(2026, 9, 12, 12, 0), {"start": "03:00", "end": None})


def test_first_start_is_the_next_window_or_now_inside_one():
    evening = datetime(2026, 9, 11, 18, 40)
    assert schedule.first_start(evening, NIGHT) == datetime(2026, 9, 12, 3, 0)
    assert schedule.first_start(datetime(2026, 9, 12, 4, 0), NIGHT) == datetime(2026, 9, 12, 4, 0)
    assert schedule.first_start(datetime(2026, 9, 12, 4, 0), {"start": "03:00", "end": None}) == datetime(2026, 9, 13, 3, 0)
    assert schedule.first_start(evening, NIGHT, datetime(2026, 9, 14, 3, 0)) == datetime(2026, 9, 14, 3, 0)


def test_parsing_times():
    assert schedule.parse_at("3:00") == (None, "03:00")
    assert schedule.parse_at("2026-09-12 03:30") == (datetime(2026, 9, 12, 3, 30), "03:30")
    with pytest.raises(ValueError, match="not a time"):
        schedule.parse_at("3am")


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "DATA", tmp_path)
    monkeypatch.setattr(paths, "DB", tmp_path / "bench.db")
    monkeypatch.setattr(paths, "RUNS", tmp_path / "runs")
    actions = []
    monkeypatch.setattr(units, "spawn", lambda run_id, foreground: actions.append(("spawn", run_id)))
    monkeypatch.setattr(units, "stop", lambda run_id: actions.append(("stop", run_id)))
    monkeypatch.setattr(units, "unit_active", lambda run_id: True)
    monkeypatch.setattr(schedule.swap, "unload", lambda: actions.append(("unload",)))
    monkeypatch.setattr(schedule, "remove_timer", lambda: actions.append(("timer off",)))
    monkeypatch.setattr(schedule.notify, "send", lambda *args, **kwargs: actions.append(("notify",)))
    monkeypatch.setattr(schedule.gpu, "contention", lambda strict=True: [])
    return store.connect(), actions


def add(db, run_id, status, not_before, window=NIGHT, created=1.0, **flags):
    store.insert_run(db, {"id": run_id, "model": run_id, "suite": "full/v1", "effort": "medium", "status": status,
                          "created": created, "flags": {"not_before": not_before.timestamp(), "window": window, **flags}})


def test_due_runs_start_one_at_a_time_in_order(world):
    db, actions = world
    night = datetime(2026, 9, 12, 3, 0)
    add(db, "second", "scheduled", night, created=2.0)
    add(db, "first", "scheduled", night, created=1.0)
    assert schedule.tick(db, datetime(2026, 9, 12, 2, 55)) is None
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 0)) == "first"
    assert store.get_run(db, "first")["status"] == "queued"
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 5)) is None
    store.update_run(db, "first", status="complete")
    assert schedule.tick(db, datetime(2026, 9, 12, 5, 0)) == "second"
    assert actions == [("spawn", "first"), ("spawn", "second")]
    store.update_run(db, "second", status="complete")
    assert schedule.tick(db, datetime(2026, 9, 12, 6, 0)) is None
    assert actions[-1] == ("timer off",)


def test_the_timer_stays_on_while_a_worker_runs_so_a_reboot_is_caught(world):
    db, actions = world
    add(db, "going", "running", datetime(2026, 9, 12, 3, 0), window=None)
    schedule.tick(db, datetime(2026, 9, 12, 4, 0))
    assert ("timer off",) not in actions


def test_a_run_still_going_when_the_window_closes_pauses_until_the_next_night(world):
    db, actions = world
    add(db, "long", "running", datetime(2026, 9, 12, 3, 0))
    assert schedule.tick(db, datetime(2026, 9, 12, 9, 0)) is None
    run = store.get_run(db, "long")
    assert run["status"] == "scheduled" and run["flags"]["paused"] == 1
    assert run["flags"]["not_before"] == datetime(2026, 9, 13, 3, 0).timestamp()
    assert actions == [("stop", "long"), ("unload",), ("notify",)]
    assert schedule.tick(db, datetime(2026, 9, 13, 3, 0)) == "long"


def test_a_missed_window_waits_for_the_next_one_instead_of_starting_by_day(world):
    db, actions = world
    add(db, "missed", "scheduled", datetime(2026, 9, 12, 3, 0))
    assert schedule.tick(db, datetime(2026, 9, 12, 14, 0)) is None
    assert store.get_run(db, "missed")["flags"]["not_before"] == datetime(2026, 9, 13, 3, 0).timestamp()


def test_a_run_without_an_end_catches_up_whenever_it_is_due(world):
    db, actions = world
    add(db, "open", "scheduled", datetime(2026, 9, 12, 3, 0), window=None)
    assert schedule.tick(db, datetime(2026, 9, 12, 14, 0)) == "open"


def test_the_timer_unit_runs_the_installed_blackwall(monkeypatch):
    monkeypatch.setattr(schedule.shutil, "which", lambda name: "/home/me/.local/bin/blackwall")
    files = schedule.unit_files()
    assert "ExecStart=/home/me/.local/bin/blackwall tick\n" in files["blackwall-tick.service"]
    assert "OnCalendar=*:0/5" in files["blackwall-tick.timer"]


def test_without_an_installed_blackwall_the_unit_falls_back_to_this_interpreter(monkeypatch):
    monkeypatch.setattr(schedule.shutil, "which", lambda name: None)
    assert f"ExecStart={schedule.sys.executable} -m blackwall.cli tick\n" in schedule.unit_files()["blackwall-tick.service"]


def test_the_deadline_is_the_end_of_the_open_window():
    assert schedule.window_deadline(NIGHT, datetime(2026, 9, 12, 4, 0)) == datetime(2026, 9, 12, 9, 0).timestamp()
    assert schedule.window_deadline(LATE, datetime(2026, 9, 12, 23, 30)) == datetime(2026, 9, 13, 7, 0).timestamp()
    assert schedule.window_deadline(NIGHT, datetime(2026, 9, 12, 12, 0)) is None
    assert schedule.window_deadline({"start": "03:00", "end": None}, datetime(2026, 9, 12, 4, 0)) is None


def test_runs_that_give_way_wait_while_other_work_holds_the_gpu(world, monkeypatch):
    db, actions = world
    busy = [[{"name": "Borderlands4.exe"}]]
    monkeypatch.setattr(schedule.gpu, "contention", lambda strict=True: busy[0])
    add(db, "polite", "scheduled", datetime(2026, 9, 12, 3, 0), **{"yield": True})
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 0)) is None
    busy[0] = []
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 5)) == "polite"


def test_a_run_past_speed_starts_beside_work_that_only_spoils_a_speed_number(world, monkeypatch):
    db, actions = world
    asked = []
    monkeypatch.setattr(schedule.gpu, "contention",
                        lambda strict=True: asked.append(strict) or ([{"name": "swtor.exe"}] if strict else []))
    add(db, "measuring", "scheduled", datetime(2026, 9, 12, 3, 0))
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 0)) is None and asked == [True]
    (schedule.paths.RUNS / "measuring").mkdir(parents=True, exist_ok=True)
    (schedule.paths.RUNS / "measuring" / "speed.json").write_text("{}")
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 5)) == "measuring" and asked[-1] is False


def test_a_run_gives_way_unless_it_asked_to_keep_the_gpu(world, monkeypatch):
    db, actions = world
    monkeypatch.setattr(schedule.gpu, "contention", lambda strict=True: [{"name": "Borderlands4.exe"}])
    add(db, "default", "scheduled", datetime(2026, 9, 12, 3, 0))
    assert schedule.gives_way({}) and not schedule.gives_way({"yield": False})
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 0)) is None
    store.update_run(db, "default", flags={**store.get_run(db, "default")["flags"], "yield": False})
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 0)) == "default"


def test_parking_counts_and_keeps_the_rest_of_the_flags(world):
    db, actions = world
    add(db, "r", "running", datetime(2026, 9, 12, 3, 0))
    assert schedule.park(db, "r", 123.0, "gave the GPU to x", "yielded", True) == 1
    assert schedule.park(db, "r", 456.0, "gave the GPU to x", "yielded", True) == 2
    run = store.get_run(db, "r")
    assert run["status"] == "scheduled" and run["flags"]["window"] == NIGHT
    assert run["flags"]["not_before"] == 456.0 and run["flags"]["parked"] == "gave the GPU to x"
    assert run["flags"]["holds_card"] is True
    schedule.park(db, "r", 789.0, "the window closed", "paused", False)
    assert store.get_run(db, "r")["flags"]["holds_card"] is False


def test_a_run_that_gave_the_gpu_away_keeps_its_place(world):
    db, actions = world
    night = datetime(2026, 9, 12, 3, 0)
    add(db, "parked", "scheduled", datetime(2026, 9, 12, 3, 10), created=1.0, yielded=1, parked="gave the GPU to cs2")
    store.update_run(db, "parked", started=1.0)
    add(db, "fresh", "scheduled", night, created=2.0)
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 0)) is None
    assert store.get_run(db, "fresh")["status"] == "scheduled"
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 10)) == "parked"
    store.update_run(db, "parked", status="complete")
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 11)) == "fresh"
    assert actions == [("spawn", "parked"), ("spawn", "fresh")]


def test_a_long_game_does_not_hand_the_card_to_a_queued_run(world):
    db, actions = world
    night = datetime(2026, 9, 12, 3, 0)
    add(db, "parked", "scheduled", night, created=1.0, yielded=9, parked="gave the GPU to cs2")
    store.update_run(db, "parked", started=1.0)
    add(db, "fresh", "scheduled", night, created=2.0)
    assert schedule.tick(db, datetime(2026, 9, 12, 5, 0)) == "parked"
    store.update_run(db, "parked", status="cancelled")
    assert schedule.tick(db, datetime(2026, 9, 12, 5, 5)) == "fresh"


def test_a_run_waiting_for_its_window_does_not_hold_the_card(world):
    db, actions = world
    night = datetime(2026, 9, 12, 3, 0)
    add(db, "paused", "scheduled", datetime(2026, 9, 13, 3, 0), created=1.0, paused=1, parked="the window closed")
    store.update_run(db, "paused", started=1.0)
    add(db, "fresh", "scheduled", night, created=2.0)
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 0)) == "fresh"


def test_a_run_that_yielded_and_then_paused_for_its_window_lets_the_card_go(world):
    db, actions = world
    night = datetime(2026, 9, 12, 3, 0)
    add(db, "long", "running", night, created=1.0, yielded=3)
    add(db, "fresh", "scheduled", night, created=2.0)
    assert schedule.tick(db, datetime(2026, 9, 12, 9, 0)) is None
    assert store.get_run(db, "long")["flags"]["holds_card"] is False
    assert schedule.in_flight(store.get_run(db, "long")) is False
    assert schedule.tick(db, datetime(2026, 9, 13, 3, 0)) == "long"


def test_an_explicit_hold_overrides_what_an_older_row_implies(world):
    db, actions = world
    add(db, "old", "scheduled", datetime(2026, 9, 12, 3, 0), yielded=2)
    store.update_run(db, "old", started=1.0)
    assert schedule.in_flight(store.get_run(db, "old")) is True
    store.update_run(db, "old", flags={**store.get_run(db, "old")["flags"], "holds_card": False})
    assert schedule.in_flight(store.get_run(db, "old")) is False


def test_only_one_tick_works_at_a_time(world):
    import fcntl
    db, actions = world
    add(db, "due", "scheduled", datetime(2026, 9, 12, 3, 0))
    with (paths.DATA / "tick.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert schedule.tick(db, datetime(2026, 9, 12, 3, 0)) is None
    assert actions == []
    assert schedule.tick(db, datetime(2026, 9, 12, 3, 0)) == "due"


def test_a_wake_up_is_armed_for_the_earliest_run_that_will_be_due(world, systemd):
    db, actions = world
    now = time.time()
    add(db, "later", "scheduled", datetime.now(), window=None)
    add(db, "sooner", "scheduled", datetime.now(), window=None)
    add(db, "distant", "scheduled", datetime.now(), window=None)
    for run_id, ahead in (("later", 1800), ("sooner", 120), ("distant", 86400)):
        store.update_run(db, run_id, flags={"not_before": now + ahead})
    schedule.arm(db)
    assert len(systemd) == 1
    command = systemd[0]
    assert command[0] == "systemd-run" and f"--unit=blackwall-wake-{int(now + 120) + 1}" in command
    assert command[-4:] == ["--user", "start", "--no-block", "blackwall-tick.service"]
    expected = datetime.fromtimestamp(int(now + 120) + 1).strftime("%Y-%m-%d %H:%M:%S")
    assert f"--on-calendar={expected}" in command


def test_nothing_is_armed_when_no_run_is_waiting_within_the_hour(world, systemd):
    db, actions = world
    add(db, "distant", "scheduled", datetime.now(), window=None)
    store.update_run(db, "distant", flags={"not_before": time.time() + 86400})
    schedule.arm(db)
    add(db, "past", "scheduled", datetime.now(), window=None)
    store.update_run(db, "past", flags={"not_before": time.time() - 5})
    schedule.arm(db)
    assert systemd == []
