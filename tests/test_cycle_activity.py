"""cycle_activity: the nightly check of whether a cycle is worth running."""
import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import cycle_activity
import listening

DAY = 86400.0
NOW = datetime(2026, 3, 10, 5, 0).timestamp()


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    for name in ('CYCLE_MIN_DAYS', 'CYCLE_MIN_PLAYS', 'CYCLE_RECENT_DAYS', 'CYCLE_USUAL_DAYS',
                 'CYCLE_QUIET_HOURS', 'CYCLE_HOUR', 'CYCLE_SAME_PLAY_SECONDS'):
        monkeypatch.delenv(name, raising=False)


def plays(per_day, days, end=NOW):
    """`per_day` plays on each of the `days` days before `end`."""
    return [end - d * DAY - i * 600 - 60 for d in range(days) for i in range(per_day)]


def test_a_busy_listener_with_plenty_heard_since_a_week_ago_gets_a_cycle():
    times = plays(2, 50, end=NOW - 3 * DAY) + plays(10, 3)          # usually 2 a day, 10 a day lately
    d = cycle_activity.decide(times, NOW - 8 * DAY, NOW)
    assert d.run and d.recent == 30 and abs(d.usual - 100 / 56 * 3) < 1e-9 and d.plays_since == 40
    assert 'busy lately' in d.reason and '40 plays since the last cycle' in d.reason


def test_no_cycle_within_a_week_of_the_last_one():
    d = cycle_activity.decide(plays(20, 10), NOW - 3 * DAY, NOW)
    assert not d.run and 'at least 7 days apart' in d.reason


def test_no_cycle_without_plays_in_the_last_days():
    times = plays(20, 20, end=NOW - 4 * DAY)
    d = cycle_activity.decide(times, NOW - 30 * DAY, NOW)
    assert not d.run and d.plays_since == 400 and d.reason == 'no plays in the last 3 days'


def test_no_cycle_when_quieter_than_usual():
    times = plays(10, 50, end=NOW - 3 * DAY) + plays(2, 3)
    d = cycle_activity.decide(times, NOW - 20 * DAY, NOW)
    assert not d.run and d.reason == 'quieter than usual: 6 plays in the last 3 days, usually 27'


def test_no_cycle_with_too_little_heard_since_the_last_one():
    times = plays(3, 10)
    d = cycle_activity.decide(times, NOW - 8 * DAY, NOW)
    assert not d.run and d.reason == '24 of 40 plays since the last cycle'


def test_a_new_listener_gets_their_first_cycle_once_busy_enough():
    assert cycle_activity.decide(plays(15, 3), None, NOW).run
    assert not cycle_activity.decide(plays(5, 3), None, NOW).run


def test_the_thresholds_can_be_set(monkeypatch):
    monkeypatch.setenv('CYCLE_MIN_DAYS', '2')
    monkeypatch.setenv('CYCLE_MIN_PLAYS', '10')
    assert cycle_activity.decide(plays(4, 3), NOW - 3 * DAY, NOW).run


def test_the_check_runs_at_the_start_of_the_quietest_hours():
    times = []
    for day in range(20):
        base = datetime(2026, 3, 9) - timedelta(days=day)
        for hour in (0, 1, 2, 9, 12, 15, 18, 21, 23):
            times.append((base + timedelta(hours=hour, minutes=10)).timestamp())
    hour, why = cycle_activity.quiet_hour(times, NOW)
    assert hour == 4 and why.startswith('0 of 180 plays fell in 04:00-07:00')     # 3, 4, 5 and 6 o'clock start empty hours


def test_equally_quiet_starts_go_from_four_oclock_on():
    times = [(datetime(2026, 3, 1) + timedelta(days=d, hours=h)).timestamp()
             for d in range(7) for h in (12, 13, 14, 15, 16, 17)]
    assert cycle_activity.quiet_hour(times, NOW)[0] == 4


def test_with_few_plays_or_a_fixed_hour_the_quiet_hour_is_not_guessed(monkeypatch):
    assert cycle_activity.quiet_hour(plays(1, 5), NOW) == (4, 'only 5 plays to go by')
    monkeypatch.setenv('CYCLE_HOUR', '2')
    assert cycle_activity.quiet_hour(plays(10, 30), NOW) == (2, 'set by CYCLE_HOUR')


def test_the_next_check_is_the_next_time_the_hour_comes_round():
    assert cycle_activity.next_check(datetime(2026, 3, 10, 1, 30), 5) == datetime(2026, 3, 10, 5, 0)
    assert cycle_activity.next_check(datetime(2026, 3, 10, 5, 0), 5) == datetime(2026, 3, 11, 5, 0)
    assert cycle_activity.next_check(datetime(2026, 3, 10, 22, 0), 5) == datetime(2026, 3, 11, 5, 0)


def test_a_plex_play_the_tracker_has_already_is_counted_once():
    tracked = [(7, 'ann', 'k1', NOW - 1000), (0, 'Ann', 'k2', NOW - 5000), (8, 'bob', 'k1', NOW - 900)]
    history = [(7, 'k1', NOW - 800),            # the tracked play of k1, scrobbled at its end
               (7, 'k1', NOW - 20000),          # an earlier play, while the tracker was down
               (7, 'k3', NOW - 700),            # a song the tracker missed
               (8, 'k1', NOW - 850)]            # someone else
    times = cycle_activity.listener_times({7}, ['ann'], tracked, history)
    assert times == sorted([NOW - 1000, NOW - 5000, NOW - 20000, NOW - 700])


def test_check_reads_the_tracker_and_plex_and_decides_for_every_listener(tmp_path, monkeypatch):
    db = str(tmp_path / 'listening.db')
    conn = sqlite3.connect(db)
    conn.executescript(listening.SCHEMA)
    for t in plays(15, 3):
        conn.execute('INSERT INTO listens (account, user, track_key, started) VALUES (?, ?, ?, ?)',
                     (7, 'ann', str(int(t)), t))
    conn.commit()
    conn.close()
    seen = {}

    class Server:
        def history(self, maxresults, mindate):
            seen['since'] = mindate
            return [SimpleNamespace(type='track', accountID=9, ratingKey='x', viewedAt=datetime.fromtimestamp(NOW - h * 3600))
                    for h in range(1, 6)] + [SimpleNamespace(type='episode', accountID=9, ratingKey='y',
                                                             viewedAt=datetime.fromtimestamp(NOW - 3600))]

    decisions, everyone = cycle_activity.check(Server(), {'ann': {7}, 'bob': {9}},
                                               {'ann': NOW - 10 * DAY, 'bob': None}, NOW, db)
    assert decisions['ann'].run and decisions['ann'].plays_since == 45
    assert not decisions['bob'].run and decisions['bob'].recent == 5
    assert len(everyone) == 50
    assert seen['since'].timestamp() == NOW - 59 * DAY
