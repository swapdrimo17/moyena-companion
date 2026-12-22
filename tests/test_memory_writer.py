"""The two lanes and the memory thread: what waits is bounded, nothing that
was counted is lost when the lanes are full, a forget is always let in, and
the control lane goes before a batch of observations.

The lanes are plain objects and are tested as such; everything else runs
the real thread on a real SQLite file in ``tmp_path``.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path

from moyena.memory import forgetting as fg
from moyena.memory import store as st
from moyena.memory import writer as wr
from moyena.memory.contract import (
    ForgetApp,
    ForgetDay,
    HourDelta,
    MemoryState,
    SittingUpdate,
    StintFinished,
)
from tests.memory_rig import (
    ALL_ON,
    DAY,
    NOON,
    OFFSET,
    Hook,
    X,
    Y,
    answer,
    count,
    preference,
    rows,
    running,
    setting,
    sitting,
    stint,
)


def write(event: object, seq: int = 1, generation: int = 1, epoch: int = 0) -> wr.Write:
    return wr.Write(event, seq, generation, epoch)  # type: ignore[arg-type]


def seconds_in(batch: wr.Batch) -> int:
    total = sum(totals.seconds for totals, _, _ in batch.totals)
    for item in batch.stints:
        assert isinstance(item.event, StintFinished)
        total += item.event.active_s
    return total


def drain(lanes: wr.Lanes) -> list[wr.Batch]:
    out: list[wr.Batch] = []
    while True:
        batch = lanes.take_observations(wr.BATCH)
        if not batch:
            return out
        out.append(batch)


# -- The control lane --------------------------------------------------------------------------


def test_the_control_lane_takes_sixty_four_and_refuses_the_next() -> None:
    lanes = wr.Lanes()
    for n in range(wr.CONTROL_CAP):
        assert lanes.put_control(write(answer(NOON + n, thread_id=n), n)) == wr.PUT_OK
    assert lanes.put_control(write(answer(NOON + 999), 999)) == wr.PUT_FULL
    assert lanes.put_control(wr.Ask(object(), 1, 0.0, DAY, 1)) == wr.PUT_FULL  # type: ignore[arg-type]
    assert lanes.control_refused == 2 and lanes.high_water == wr.CONTROL_CAP
    taken = lanes.take_control(block=False)
    assert [c.seq for c in taken if isinstance(c, wr.Write)] == list(range(wr.CONTROL_CAP))
    assert lanes.put_control(write(answer(NOON + 999), 999)) == wr.PUT_OK  # room again


def test_a_forget_and_a_stop_are_let_in_however_full_the_lane_is() -> None:
    lanes = wr.Lanes()
    for n in range(wr.CONTROL_CAP):
        lanes.put_control(write(answer(NOON + n, thread_id=n), n))
    order = fg.order_for(ForgetDay(DAY), NOON, OFFSET)
    tombstone = fg.tombstone_for(ForgetDay(DAY), 500, NOON)
    for command in (wr.Forget(order, tombstone, 1), wr.Sweep(frozenset()), wr.Stop(), wr.Flush()):
        assert lanes.put_control(command, always=True) == wr.PUT_OK
    assert lanes.control_refused == 0
    taken = lanes.take_control(block=False)
    assert len(taken) == wr.CONTROL_CAP + 4 and isinstance(taken[wr.CONTROL_CAP], wr.Forget)
    assert not lanes.has_control()


def test_changes_to_one_setting_within_a_second_wait_as_one() -> None:
    lanes = wr.Lanes()
    assert lanes.put_control(write(setting(NOON, "quiet"), 1)) == wr.PUT_OK
    assert lanes.put_control(write(setting(NOON, "balanced"), 2)) == wr.PUT_OK
    assert lanes.put_control(write(setting(NOON + 1, "companion"), 3)) == wr.PUT_OK
    assert lanes.settings_merged == 2
    # Not merged: another setting, another topic, later, or across a forget.
    other = replace(setting(NOON, "on"), setting="bubbles")
    lanes.put_control(write(other, 4))
    lanes.put_control(write(setting(NOON, "quiet", topic="break"), 5))
    lanes.put_control(write(setting(NOON + 3, "quiet"), 6))
    lanes.put_control(write(setting(NOON, "quiet"), 7, epoch=1))
    taken = [c for c in lanes.take_control(block=False) if isinstance(c, wr.Write)]
    assert len(taken) == 5 and lanes.settings_merged == 2
    first = taken[0].event
    assert first == setting(NOON, "companion") and taken[0].seq == 1  # the last word, once


def test_updates_of_one_sitting_wait_as_one_and_their_hours_add_up() -> None:
    lanes = wr.Lanes()
    hour = (HourDelta(DAY, 12, 100, 120),)
    lanes.put_observation(write(sitting(1, NOON, 120, active=100, hours=hour), 1))
    later = (HourDelta(DAY, 12, 50, 60), HourDelta(DAY, 13, 30, 40))
    lanes.put_observation(write(sitting(1, NOON, 220, active=180, hours=later), 2))
    lanes.put_observation(write(sitting(2, NOON, 60), 3))
    lanes.put_observation(write(sitting(1, NOON, 300), 4, epoch=1))  # after a forget: apart
    assert lanes.observation_count() == 3
    batch = lanes.take_observations(wr.BATCH)
    first = batch.sittings[0]
    assert isinstance(first.event, SittingUpdate) and first.seq == 2
    assert first.event.active_s == 180 and first.event.span.to_at == NOON + 220
    assert first.event.hours == (HourDelta(DAY, 12, 150, 180), HourDelta(DAY, 13, 30, 40))
    assert lanes.observation_count() == 0


# -- The observation lane ------------------------------------------------------------------------


def test_the_observation_lane_never_grows_past_its_cap_and_no_second_is_lost() -> None:
    lanes = wr.Lanes()
    sent = 0
    for n in range(3 * wr.OBSERVATION_CAP):
        app = (X, Y)[n % 2]
        seconds = 10 + n % 50
        assert lanes.put_observation(write(stint(app, NOON + n * 60, 60, active=seconds), n))
        sent += seconds
        assert lanes.observation_count() <= wr.OBSERVATION_CAP
    assert lanes.high_water <= wr.OBSERVATION_CAP
    assert lanes.stint_rows_dropped >= 2 * wr.OBSERVATION_CAP  # rows given up, time kept
    assert lanes.observations_dropped == 0
    batches = drain(lanes)
    assert sum(seconds_in(batch) for batch in batches) == sent
    assert all(len(batch) <= wr.BATCH for batch in batches)
    folded = [totals for batch in batches for totals, _, _ in batch.totals]
    assert sorted(t.bundle_id for t in folded) == sorted([X, Y])
    assert sum(sum(t.stints.values()) for t in folded) == lanes.stint_rows_dropped


def test_a_batch_brings_its_sittings_first_so_their_stints_find_them() -> None:
    lanes = wr.Lanes()
    for n in range(100):
        lanes.put_observation(write(stint(Y, NOON + n * 60, 60, sitting_key=1), n))
    lanes.put_observation(write(sitting(1, NOON, 6000), 200))
    batch = lanes.take_observations(wr.BATCH)
    assert len(batch.sittings) == 1 and len(batch) == wr.BATCH
    assert lanes.observation_count() == 100 - (wr.BATCH - 1)


def test_when_nothing_can_be_folded_an_observation_is_dropped_and_counted() -> None:
    lanes = wr.Lanes()
    for key in range(wr.OBSERVATION_CAP):
        assert lanes.put_observation(write(sitting(key, NOON + key, 60), key))
    assert not lanes.put_observation(write(sitting(9999, NOON, 60), 9999))
    assert lanes.put_observation(write(sitting(5, NOON + 5, 90), 10_000))  # an update still fits
    assert not lanes.put_observation(write(stint(Y, NOON, 60), 10_001))
    assert lanes.observation_count() == wr.OBSERVATION_CAP
    assert lanes.observations_dropped == 2
    assert lanes.discard_observations() == wr.OBSERVATION_CAP and lanes.observation_count() == 0


def test_closed_lanes_take_nothing_and_hand_back_what_was_left() -> None:
    lanes = wr.Lanes()
    lanes.put_control(wr.Flush(), always=True)
    assert not lanes.close_if_idle()  # a command waits
    assert [type(c) for c in lanes.close()] == [wr.Flush]
    assert lanes.closed
    assert lanes.put_control(wr.Stop(), always=True) == wr.PUT_CLOSED
    assert not lanes.put_observation(write(stint(Y, NOON, 60)))
    assert lanes.take_control(block=True) == []  # does not wait on closed lanes


# -- The thread ----------------------------------------------------------------------------------


def start_writer(folder: Path, reports: list[wr.Report], **more: object) -> wr.Writer:
    writer = wr.Writer(
        folder,
        settings=ALL_ON,
        private=(),
        consent=1,
        report=lambda _, report: reports.append(report),
        wall=lambda: float(NOON),
        monotonic=time.monotonic,
        **more,  # type: ignore[arg-type]
    )
    writer.generation = writer.wiped_generation = 1
    writer.start()
    return writer


def test_the_thread_has_its_name_opens_the_file_and_stops_when_it_has_nothing_left(
    tmp_path: Path,
) -> None:
    reports: list[wr.Report] = []
    hook = Hook()
    writer = start_writer(tmp_path / "memory", reports, step=hook)
    assert writer.name == wr.THREAD_NAME == "moyena-memory" and writer.daemon
    writer.lanes.put_control(wr.Consent(1), always=True)
    writer.lanes.put_control(write(answer(NOON), 1))
    writer.lanes.put_observation(write(stint(Y, NOON, 300), 2))
    writer.lanes.put_control(wr.Flush(), always=True)
    writer.lanes.put_control(wr.Stop(when_idle=True), always=True)
    writer.join(10)
    assert not writer.is_alive() and writer.lanes.closed
    kinds = [type(report) for report in reports]
    assert kinds == [wr.Opened, wr.Consented, wr.Stopped]
    opened, stopped = reports[0], reports[-1]
    assert isinstance(opened, wr.Opened) and opened.failure is None and opened.preferences == ()
    assert isinstance(stopped, wr.Stopped) and stopped.file and not stopped.crashed
    file = tmp_path / "memory" / st.FILENAME
    assert count(file, "interaction") == 1 and count(file, "app_stint") == 1
    assert hook.threads == {writer.ident}  # every step ran on the memory thread
    assert writer.commits >= 3 and writer.unit_longest_s < 5.0


def test_without_the_users_agreement_the_thread_makes_no_file(tmp_path: Path) -> None:
    reports: list[wr.Report] = []
    writer = wr.Writer(
        tmp_path / "memory",
        settings=ALL_ON,
        private=(),
        consent=0,
        report=lambda _, report: reports.append(report),
        wall=lambda: float(NOON),
        monotonic=time.monotonic,
    )
    writer.start()
    writer.lanes.put_control(write(answer(NOON), 1))
    writer.lanes.put_observation(write(stint(Y, NOON, 300), 2))
    writer.lanes.put_control(wr.Flush(), always=True)
    writer.lanes.put_control(wr.Stop(when_idle=True), always=True)
    writer.join(10)
    assert not writer.is_alive() and not (tmp_path / "memory").exists()
    assert reports == [wr.Opened(None, False, 0, (), False, False), wr.Stopped(False)]


def test_the_control_lane_goes_before_a_batch_the_writer_already_holds(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.hold("batch_held")
        rig.service.submit(stint(Y, NOON, 300))
        rig.service.flush()
        assert hook.held.wait(10)
        rig.service.submit(answer(NOON))
        seen = len(hook.seen)
        hook.release()
        rig.settle()
        after = hook.seen[seen:]
        assert after.index("group_before_commit") < after.index("batch_before_commit")
        assert count(rig.file, "interaction") == 1 and count(rig.file, "app_stint") == 1


def test_answers_that_wait_together_are_committed_together(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.hold("group_before_commit")
        rig.service.submit(answer(NOON, thread_id=1))
        assert hook.held.wait(10)
        before = rig.service.stats()["commits"]
        for n in range(20):
            rig.service.submit(answer(NOON + 60 + n, thread_id=10 + n))
        rig.service.submit(preference(NOON + 100))
        hook.release()
        rig.settle()
        assert count(rig.file, "interaction") == 21 and count(rig.file, "preference") == 1
        assert rig.service.stats()["commits"] - before == 2  # the one held, and the group


def test_one_refused_row_does_not_take_its_group_with_it(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.hold("group_before_commit")
        rig.service.submit(answer(NOON, thread_id=1))
        assert hook.held.wait(10)
        writer = rig.service._writer
        assert writer is not None
        rig.service.submit(answer(NOON + 60, thread_id=2))
        bad = replace(answer(NOON + 61, thread_id=3), topic="Not A Topic")
        writer.lanes.put_control(write(bad, 5000, rig.service.generation, rig.service._epoch))
        rig.service.submit(answer(NOON + 62, thread_id=4))
        hook.release()
        rig.settle()
        assert rows(rig.file, "SELECT thread_id FROM interaction ORDER BY 1") == [(1,), (2,), (4,)]
        assert rig.service.state is MemoryState.ON


def test_a_flush_that_fails_keeps_its_batch_for_the_next_one(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.fail["batch_before_commit"] = 1
        rig.service.submit(sitting(1, NOON, 600))
        rig.service.submit(stint(Y, NOON, 300, sitting_key=1))
        rig.flush()
        assert count(rig.file, "sitting") == 0 and count(rig.file, "app_stint") == 0
        assert rig.service.state is MemoryState.ON
        rig.service.submit(stint(Y, NOON + 300, 200, sitting_key=1))
        rig.flush()
        assert count(rig.file, "sitting") == 1 and count(rig.file, "app_stint") == 2
        assert rows(rig.file, "SELECT active_s, stints FROM sitting_app") == [(500, 2)]


def test_a_batch_that_failed_is_still_written_when_the_app_quits(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.fail["batch_before_commit"] = 1
        rig.service.submit(stint(Y, NOON, 300))
        rig.flush()
        assert count(rig.file, "app_stint") == 0
    assert count(rig.file, "app_stint") == 1


def test_what_was_submitted_before_memory_was_turned_off_is_not_written_after(
    tmp_path: Path,
) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.hold("batch_before_commit")
        rig.service.submit(stint(Y, NOON, 300))
        rig.service.submit(stint(X, NOON + 300, 300))
        rig.service.flush()
        assert hook.held.wait(10)  # the batch is inside its transaction
        rig.service.submit(stint(Y, NOON + 600, 300))  # and one more waits in the lane
        rig.service.set_settings(replace(ALL_ON, enabled=False))
        hook.release()
        rig.settle()
        rig.poster.until(lambda: not [t for t in threading.enumerate() if t.name == wr.THREAD_NAME])
        assert count(rig.file, "app_stint") == 0 and count(rig.file, "app") == 0
        assert count(rig.file, "day_app") == 0


def test_when_the_lane_overflows_the_totals_in_the_file_are_still_exact(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.hold("group_before_commit")
        rig.service.submit(answer(NOON, thread_id=1))
        assert hook.held.wait(10)  # the memory thread is busy: everything piles up
        rig.service.submit(sitting(1, NOON, 3 * 3600))
        sent = {X: 0, Y: 0}
        for n in range(1500):
            app = (X, Y)[n % 3 == 0]
            seconds = 61 + n % 7
            rig.service.submit(stint(app, NOON + n * 7, 7, active=seconds, sitting_key=1))
            sent[app] += seconds
        writer = rig.service._writer
        assert writer is not None and writer.lanes.observation_count() <= wr.OBSERVATION_CAP
        hook.release()
        rig.flush()
        found = rows(
            rig.file, "SELECT a.bundle_id, d.active_s FROM day_app d JOIN app a USING (app_id)"
        )
        per_app = {str(app): seconds for app, seconds in found}
        assert per_app == sent
        assert rows(rig.file, "SELECT SUM(stints) FROM day_app") == [(1500,)]
        assert rows(rig.file, "SELECT SUM(active_s) FROM sitting_app") == [(sum(sent.values()),)]
        assert rows(rig.file, "SELECT SUM(active_s) FROM hour_app") == [(sum(sent.values()),)]
        assert count(rig.file, "app_stint") < 1500  # some gave up their rows, none its time
        stats = rig.service.stats()
        assert stats["queue_high_water"] <= wr.OBSERVATION_CAP + wr.CONTROL_CAP
        assert stats["dropped"] == 0


def test_a_delete_named_in_the_marker_is_carried_out_when_the_file_is_opened(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "memory"
    with running(folder) as rig:
        rig.service.submit(stint(X, NOON, 300))
        rig.service.submit(stint(Y, NOON + 300, 300))
        rig.flush()
    order = fg.order_for(ForgetApp(X), NOON, OFFSET)
    assert order is not None
    fg.Marker(folder).add(order)
    with running(folder) as rig:
        assert rows(rig.file, "SELECT bundle_id FROM app") == [(Y,)]
        assert not (folder / fg.MARKER_NAME).exists()
        assert rows(rig.file, "SELECT active_s FROM day_app") == [(300,)]
