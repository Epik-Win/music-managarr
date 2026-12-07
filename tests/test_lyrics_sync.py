"""Synced lyrics are lined up with the singing (lyrics_sync.py)."""
import os

import pytest

import lyrics_files
import lyrics_sync as ls

VERSES = ["the river runs through quiet towns", "a lantern swinging in the rain", "old roads remember every name",
          "we sang it loud along the pier", "the morning finds us far from here", "paper boats on silver tide"]
CHORUS = ["city lights are calling me home", "I keep on running through the night"]


def _lrc(first: float = 2.7, unique: bool = False) -> str:
    """A 3-minute song, a line every 4 s; choruses repeat unless `unique`."""
    lines, t, n = [], first, 0
    while t < 175:
        if unique:
            text = f"{VERSES[n % len(VERSES)]} number {n}"
        else:
            text = CHORUS[n % 2] if (n // 4) % 2 else VERSES[n % len(VERSES)]
        lines.append(f"[{int(t // 60):02d}:{t % 60:05.2f}]{text}")
        t, n = t + 4.0, n + 1
    return "[ar:Ivy Lane]\n" + "\n".join(lines)


def _sung(lrc: str, late: float = 0.2):
    """What Whisper hears in the three 28-s clips of a 3-minute song (at 36,
    72 and 108 s): each line, a little after it starts."""
    return [(t + late, text) for t, text in ls.parse(lrc) if any(c <= t <= c + 28 for c in (36, 72, 108))]


GOOD = _lrc(2.7)
LATE = _lrc(8.85)


# -- the lyrics --------------------------------------------------------------------------

def test_parse_and_shift():
    assert ls.parse("[ar:Someone]\n[00:01.00][00:10.50]la la la\n[00:03.00]\n[00:02.00]hey") == \
        [(1.0, 'la la la'), (2.0, 'hey'), (10.5, 'la la la')]
    assert ls.shift("[00:02.70]a\n[00:59.50]b", 6.15) == "[00:08.85]a\n[01:05.65]b"
    assert ls.shift("[00:01.00]a", -3) == "[00:00.00]a"
    assert ls.plain("[ar:x]\n[00:01.00]one\n[00:02.00]two") == "one\ntwo"


def test_repeated_choruses_are_matched_to_the_lines_near_them():
    median, matched, agreeing = ls.alignment(ls.parse(GOOD), _sung(GOOD))
    assert abs(median - 0.2) < 0.01 and matched == agreeing and matched >= 15
    median, matched, agreeing = ls.alignment(ls.parse(LATE), _sung(GOOD))
    assert abs(median + 5.95) < 0.01                                # its lines come 5.95 s late


def test_a_clip_without_timing_is_tried_again_and_long_segments_are_left_out(tmp_path, monkeypatch):
    import lyrics_id
    song = tmp_path / 'x.mp3'
    song.write_bytes(b'')
    starts, answers = [], [
        [{'start': 0, 'end': 28.0, 'text': 'everything in one untimed piece'}],
        [{'start': 1.0, 'end': 4.0, 'text': 'city lights are calling'}, {'start': 5.0, 'end': 20.0, 'text': 'too long'}],
        [{'start': 2.0, 'end': 5.0, 'text': 'paper boats on silver tide'}],
        [{'start': 3.0, 'end': 6.0, 'text': 'old roads remember every name'}]]

    def ffmpeg(cmd, **kw):
        starts.append(float(cmd[cmd.index('-ss') + 1]))
        open(cmd[-1], 'wb').close()
    monkeypatch.setattr(ls.subprocess, 'run', ffmpeg)
    monkeypatch.setattr(lyrics_id, 'whisper_url', lambda: 'http://stt')
    monkeypatch.setattr(ls.requests, 'post', lambda *a, **kw: type('R', (), {
        'raise_for_status': lambda self: None, 'json': lambda self: {'segments': answers.pop(0)}})())
    phrases = ls.sung_phrases(str(song), 200.0)
    assert starts == [40.0, 41.0, 80.0, 120.0]
    assert phrases == [(42.0, 'city lights are calling'), (82.0, 'paper boats on silver tide'),
                       (123.0, 'old roads remember every name')]


# -- one song ----------------------------------------------------------------------------------

@pytest.fixture
def song(tmp_path, monkeypatch):
    path = tmp_path / 'City Lights.mp3'
    path.write_bytes(b'')
    monkeypatch.setattr(lyrics_files, '_song', lambda p: {'artist': 'Ivy Lane', 'title': 'City Lights', 'album': 'X',
                                                         'length': 180.0})
    records = []
    monkeypatch.setattr(lyrics_files, 'synced_records', lambda s: records)

    def setup(lrc, phrases, lrclib=()):
        (tmp_path / 'City Lights.lrc').write_text(lrc)
        records[:] = [{'id': i, 'syncedLyrics': text} for i, text in enumerate(lrclib, 1)]
        monkeypatch.setattr(ls, 'sung_phrases', lambda p, length: phrases)
        return str(path)
    return setup, tmp_path


def _lrc_of(tmp_path):
    p = tmp_path / 'City Lights.lrc'
    return p.read_text() if p.exists() else None


def test_lyrics_that_line_up_are_kept(song):
    setup, tmp = song
    assert ls.check(setup(GOOD, _sung(GOOD), [LATE])) == 'in sync' and _lrc_of(tmp) == GOOD


def test_a_late_version_is_replaced_by_the_record_that_lines_up(song):
    setup, tmp = song
    assert ls.check(setup(LATE, _sung(GOOD), [LATE, GOOD])) == 'replaced'
    assert _lrc_of(tmp).strip() == GOOD.strip()


def test_lyrics_consistently_late_are_shifted(song):
    setup, tmp = song
    late = _lrc(5.7, unique=True)
    assert ls.check(setup(late, _sung(_lrc(2.7, unique=True)))) == 'shifted'
    assert abs(ls.parse(_lrc_of(tmp))[0][0] - 2.9) < 0.05             # moved by the median offset (-2.8 s)


def test_a_version_measured_far_off_matched_the_wrong_lines(song):
    setup, tmp = song
    far = _lrc(2.7 + 15, unique=True)
    assert ls.check(setup(far, _sung(_lrc(2.7, unique=True)), [far])) == 'unsynced'      # no 15 s shift


def test_a_version_holding_part_of_the_song_is_not_written(song):
    setup, tmp = song
    unique = _lrc(2.7, unique=True)
    half = "\n".join(line for line in unique.splitlines() if line.startswith("[02:"))       # from 2:00 on only
    late = ls.shift(unique, 3.0)
    assert ls.check(setup(late, _sung(unique), [half])) == 'shifted'    # its own words, all of them, shifted
    assert ls.parse(_lrc_of(tmp))[0][0] < 3.0


def test_nothing_changes_without_whisper_or_without_recognised_words(song):
    setup, tmp = song
    assert ls.check(setup(LATE, None)) == 'error' and _lrc_of(tmp) == LATE
    other = [(t, 'completely different words sung here') for t, _ in _sung(GOOD)]
    assert ls.check(setup(LATE, other)) == 'unverifiable' and _lrc_of(tmp) == LATE


def test_words_that_match_with_no_timing_that_agrees_become_plain_lyrics(song):
    setup, tmp = song
    scattered = [(t + (9 if i % 2 else -9), text) for i, (t, text) in enumerate(_sung(_lrc(2.7, unique=True)))]
    assert ls.check(setup(_lrc(2.7, unique=True), scattered)) == 'unsynced'
    assert _lrc_of(tmp) is None and (tmp / 'City Lights.txt').read_text().startswith(VERSES[0])


# -- the daily pass ---------------------------------------------------------------------------------

def test_the_newest_lyrics_are_checked_first_once_each(tmp_path, monkeypatch):
    for name, age in (('Old', 1000), ('New', 10)):
        (tmp_path / f'{name}.mp3').write_bytes(b'')
        (tmp_path / f'{name}.lrc').write_text(GOOD)
        os.utime(tmp_path / f'{name}.lrc', (0, 2_000_000_000 - age))
    checked = []
    monkeypatch.setattr(ls, 'check', lambda path: checked.append(os.path.basename(path)) or 'in sync')
    ls.recheck(limit=1, pause=0, root=str(tmp_path))
    ls.recheck(limit=5, pause=0, root=str(tmp_path))
    ls.recheck(limit=5, pause=0, root=str(tmp_path))
    assert checked == ['New.mp3', 'Old.mp3']
    (tmp_path / 'Old.lrc').write_text(LATE)                          # changed since: checked again
    ls.recheck(limit=5, pause=0, root=str(tmp_path))
    assert checked[-1] == 'Old.mp3' and len(checked) == 3


def test_the_pass_stops_when_whisper_keeps_failing(tmp_path, monkeypatch):
    for i in range(6):
        (tmp_path / f'{i}.mp3').write_bytes(b'')
        (tmp_path / f'{i}.lrc').write_text(GOOD)
    calls = []
    monkeypatch.setattr(ls, 'check', lambda path: calls.append(path) or 'error')
    assert ls.recheck(limit=6, pause=0, root=str(tmp_path)) == {'error': ls.ERRORS_TO_STOP}
