"""cycle_schedule: the nightly check's state, kept on disk."""
from datetime import timedelta

import cycle_schedule


def test_the_next_check_is_kept_across_restarts(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    when = cycle_schedule.now() + timedelta(hours=5)
    cycle_schedule.set_next_check(when, 5, 'quietest')
    assert cycle_schedule.next_check() == when
    data = cycle_schedule.load()
    assert data['hour'] == 5 and data['hour_reason'] == 'quietest'


def test_each_listeners_last_cycle_and_check_are_kept(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    assert cycle_schedule.last_cycle('alice') is None
    cycle_schedule.record_check('alice', {'run': True, 'reason': 'busy lately', 'plays_since': 52})
    cycle_schedule.mark_cycle('alice')
    entry = cycle_schedule.user('alice')
    assert entry['run'] and entry['plays_since'] == 52 and entry['checked']
    assert cycle_schedule.now() - cycle_schedule.last_cycle('alice') < timedelta(seconds=5)
    assert cycle_schedule.user('bob') == {}


def test_a_listener_without_a_record_counts_the_last_full_pass(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    ended = cycle_schedule.now() - timedelta(days=18)
    cycle_schedule.save({'next_due': (ended + timedelta(days=30)).isoformat(), 'completed': ended.isoformat()})
    assert cycle_schedule.last_cycle('alice') == ended
    cycle_schedule.mark_cycle('alice')
    assert cycle_schedule.last_cycle('alice') > ended and cycle_schedule.last_cycle('bob') == ended


def test_an_interrupted_night_carries_on_with_who_is_still_due(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    cycle_schedule.begin_night(['alice', 'bob', 'carol'])
    cycle_schedule.mark_cycle('alice')
    cycle_schedule.mark_cycle('dave')                    # not due tonight: not part of the night
    data = cycle_schedule.load()
    assert cycle_schedule.night_in_progress(data)
    assert cycle_schedule.still_due(data) == ['bob', 'carol']

    cycle_schedule.finish_night()
    data = cycle_schedule.load()
    assert not cycle_schedule.night_in_progress(data) and cycle_schedule.still_due(data) == []


def test_a_night_left_unfinished_too_long_ago_is_not_carried_on(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    cycle_schedule.begin_night(['alice'])
    data = cycle_schedule.load()
    data['night']['started'] = (cycle_schedule.now() - timedelta(hours=cycle_schedule.RESUME_HOURS + 1)).isoformat()
    cycle_schedule.save(data)
    assert cycle_schedule.night_in_progress(cycle_schedule.load())
    assert cycle_schedule.still_due(cycle_schedule.load()) == []


def test_missing_or_corrupt_schedule_is_empty(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    assert cycle_schedule.load() == {}
    (tmp_path / 'cycle_schedule.json').write_text('not json')
    assert cycle_schedule.load() == {}
    assert cycle_schedule.next_check() is None
    assert cycle_schedule.still_due(cycle_schedule.load()) == []
