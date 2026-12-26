"""Every song lives in albums/; which are new or soon to go is kept as
relative symlinks outside the library, which follow a song that moves and
are dropped (never anything deleted) when a song is gone."""
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import library_state


@pytest.fixture
def library(tmp_path, monkeypatch):
    """The container's layout: /app/data/library beside /music/albums."""
    albums = tmp_path / 'music' / 'albums'
    state = tmp_path / 'app' / 'data' / 'library'
    albums.mkdir(parents=True)
    monkeypatch.setattr(library_state, 'LIBRARY_ROOT', str(albums))
    monkeypatch.setattr(library_state, 'STATE_DIR', str(state))
    return albums, state


def _song(albums, rel, data=b'audio'):
    path = albums / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def test_a_probationary_song_is_a_relative_link_dated_when_it_arrived(library):
    albums, state = library
    song = _song(albums, 'Artist/Album/Song.mp3')
    assert library_state.mark(song, library_state.PROBATION, since=1_700_000_000)
    link = state / 'probation' / 'Artist' / 'Album' / 'Song.mp3'
    assert link.is_symlink() and not os.readlink(link).startswith('/')
    assert os.path.samefile(link, song)
    assert library_state.state_of(song) == library_state.PROBATION
    assert library_state.since(song) == 1_700_000_000
    assert library_state.songs(library_state.PROBATION) == [(song, 1_700_000_000)]


def test_links_resolve_from_another_mount_root(library, tmp_path):
    """The host sees /srv/media/app/data and /srv/media/music where the
    container sees /app/data and /music: relative links work in both."""
    albums, state = library
    song = _song(albums, 'A/B/c.flac')
    library_state.mark(song, library_state.SOON_TO_GO)
    moved_root = tmp_path.parent / (tmp_path.name + '-host')
    os.rename(tmp_path, moved_root)
    try:
        link = moved_root / 'app' / 'data' / 'library' / 'soon_to_go' / 'A' / 'B' / 'c.flac'
        assert link.read_bytes() == b'audio'
    finally:
        os.rename(moved_root, tmp_path)


def test_a_song_is_in_one_state_at_most(library):
    albums, state = library
    song = _song(albums, 'A/B/c.mp3')
    library_state.mark(song, library_state.PROBATION)
    library_state.mark(song, library_state.SOON_TO_GO)
    assert library_state.state_of(song) == library_state.SOON_TO_GO
    assert not (state / 'probation' / 'A').exists()            # emptied folders go too
    assert library_state.counts() == {'probation': 0, 'soon_to_go': 1}


def test_files_outside_albums_are_never_marked(library, tmp_path):
    outside = tmp_path / 'music' / 'archive' / 'x.mp3'
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b'a')
    assert not library_state.mark(str(outside), library_state.PROBATION)
    assert library_state.state_of(str(outside)) is None


def test_a_link_follows_a_song_moved_behind_its_back(library):
    """Lidarr or a CLI cleanup moved the file without telling: same inode."""
    albums, state = library
    song = _song(albums, 'Artist/Title/Song.mp3')
    library_state.mark(song, library_state.PROBATION, since=1_600_000_000)
    new_place = albums / 'Artist' / 'Album (2024)' / 'Artist - Album - 01 - Song.mp3'
    new_place.parent.mkdir(parents=True)
    os.rename(song, new_place)
    assert library_state.repair() == {'repointed': 1, 'dropped': 0}
    assert library_state.state_of(str(new_place)) == library_state.PROBATION
    assert library_state.since(str(new_place)) == 1_600_000_000
    assert not (state / 'probation' / 'Artist' / 'Title').exists()


def test_a_link_to_a_song_that_is_gone_is_dropped_and_nothing_deleted(library):
    albums, state = library
    song = _song(albums, 'A/B/c.mp3')
    keep = _song(albums, 'A/B/d.mp3')
    library_state.mark(song, library_state.SOON_TO_GO)
    os.remove(song)
    assert library_state.repair() == {'repointed': 0, 'dropped': 1}
    assert library_state.songs(library_state.SOON_TO_GO) == []
    assert os.path.exists(keep)


def test_a_reported_move_carries_the_state_and_the_lyrics(library):
    albums, state = library
    song = _song(albums, 'A/Title/Song.mp3')
    Path(song).with_suffix('.lrc').write_text('[00:01.00] la')
    library_state.mark(song, library_state.PROBATION, since=1_650_000_000)
    target = albums / 'A' / 'Album' / 'Song.mp3'
    target.parent.mkdir(parents=True)
    os.rename(song, target)
    library_state.moved(song, str(target))
    assert library_state.state_of(str(target)) == library_state.PROBATION
    assert library_state.since(str(target)) == 1_650_000_000
    assert target.with_suffix('.lrc').read_text() == '[00:01.00] la'


# -- the library review after a night's cycles -------------------------------------

@pytest.fixture
def review_env(library, tmp_path, monkeypatch):
    """Two users' databases, a Plex section listing the songs, Lidarr reachable."""
    import library_review
    albums, _state = library
    data = tmp_path / 'data'
    for user in ('ann', 'bob'):
        (data / user).mkdir(parents=True)
        conn = sqlite3.connect(data / user / 'music_ai.db')
        conn.execute('CREATE TABLE track_scores (track_id TEXT PRIMARY KEY, title TEXT, artist TEXT, score REAL, '
                     'rating INTEGER, view_count INTEGER, skip_count INTEGER, last_played INTEGER)')
        conn.execute('CREATE TABLE blacklist (id INTEGER PRIMARY KEY, user_id TEXT, title TEXT, artist TEXT, '
                     'reason TEXT, rating REAL, UNIQUE(user_id, title, artist))')
        conn.execute('CREATE TABLE deletions (id INTEGER PRIMARY KEY, track_id TEXT, title TEXT, artist TEXT, '
                     'score REAL, reason TEXT, archived BOOLEAN)')
        conn.commit()
        conn.close()
    monkeypatch.setattr(library_review, 'DATA_DIR', str(data))
    monkeypatch.setattr(library_review, 'load_lidarr', lambda: (True, None))
    monkeypatch.setattr(library_review, 'night_started', lambda: time.time() - 3600)
    monkeypatch.setattr(library_review, 'free_gb', lambda path: 100.0)
    tracks = {}

    def add(rel, scores=(), probation_since=None, added=None, skips=(), ratings=()):
        """A song with each user's score; a score above 0 means they played it,
        and `skips` / `ratings` (per user) add skips and Plex ratings (0–10)."""
        path = _song(albums, rel)
        key = f'/library/metadata/{len(tracks) + 1}'
        added_at = datetime.fromtimestamp(added if added is not None else time.time() - 90 * 86400)
        tracks[path] = SimpleNamespace(key=key, addedAt=added_at)
        for i, (user, score) in enumerate(zip(('ann', 'bob'), scores)):
            skip = skips[i] if i < len(skips) else 0
            rating = ratings[i] if i < len(ratings) else 0
            conn = sqlite3.connect(data / user / 'music_ai.db')
            conn.execute('INSERT INTO track_scores (track_id, score, view_count, skip_count, rating, last_played) '
                         'VALUES (?, ?, ?, ?, ?, ?)', (key, score, 1 if score > 0 else 0, skip, rating,
                                                       int(time.time()) if score > 0 else 0))
            conn.commit()
            conn.close()
        if probation_since is not None:
            library_state.mark(path, library_state.PROBATION, since=probation_since)
        return path

    monkeypatch.setattr(library_review, 'plex_tracks_by_path', lambda section: dict(tracks))
    section = SimpleNamespace(update=lambda: None)
    return library_review, section, add, data


def _blacklisted(data, user):
    return [r[0] for r in sqlite3.connect(data / user / 'music_ai.db').execute('SELECT title FROM blacklist')]


def test_a_probationary_song_any_user_loves_graduates(review_env):
    review, section, add, _data = review_env
    loved = add('A/B/loved.mp3', scores=(0.1, 0.6), probation_since=time.time() - 86400)
    review.review(section, 'end')
    assert library_state.state_of(loved) is None and os.path.exists(loved)


def test_probation_ends_after_probation_days(review_env):
    """A song on probation for PROBATION_DAYS its listeners judge low goes;
    younger ones, judged as low, wait."""
    review, section, add, data = review_env
    judged_low = add('A/B/judged_low.mp3', scores=(0.0, 0.05), probation_since=time.time() - 40 * 86400,
                     skips=(0, 4))
    Path(judged_low).with_suffix('.lrc').write_text('x')
    played = add('A/B/played.mp3', scores=(0.3, 0.0), probation_since=time.time() - 40 * 86400)
    fresh = add('A/C/fresh.mp3', scores=(0.0,), probation_since=time.time() - 60, added=time.time() - 60,
                skips=(1,))
    three_weeks = add('A/C/three_weeks.mp3', scores=(0.0, 0.05), probation_since=time.time() - 21 * 86400,
                      skips=(0, 4))
    review.review(section, 'end')
    assert not os.path.exists(judged_low) and not os.path.exists(Path(judged_low).with_suffix('.lrc'))
    assert _blacklisted(data, 'ann') == ['judged_low'] and _blacklisted(data, 'bob') == ['judged_low']
    assert library_state.state_of(played) == library_state.PROBATION
    assert library_state.state_of(fresh) == library_state.PROBATION and os.path.exists(fresh)
    assert library_state.state_of(three_weeks) == library_state.PROBATION and os.path.exists(three_weeks)


def test_a_song_nobody_played_skipped_or_rated_is_not_judged(review_env, monkeypatch):
    """No play, skip or rating says nothing about anyone's taste: the song
    stays on probation, with plenty of space or not."""
    review, section, add, _data = review_env
    unheard = add('A/B/unheard.mp3', scores=(0.0, 0.0), probation_since=time.time() - 40 * 86400)
    done = review.review(section, 'end')
    assert done['not_heard_yet'] == [unheard] and done['probation_deleted'] == []
    monkeypatch.setattr(review, 'free_gb', lambda path: 30.0)  # higher bar, still no space sweep
    review.review(section, 'end')
    assert os.path.exists(unheard) and library_state.state_of(unheard) == library_state.PROBATION


def test_skips_and_ratings_judge_a_song(review_env):
    """Skipped without ever being played to the end, or rated 1★: judged low
    and deleted. Rated 4★: graduates whatever its plays."""
    review, section, add, _data = review_env
    old = time.time() - 40 * 86400
    skipped = add('A/B/skipped.mp3', scores=(0.0,), probation_since=old, skips=(2,))
    one_star = add('A/B/one_star.mp3', scores=(0.34,), probation_since=old, ratings=(2,))
    four_stars = add('A/B/four_stars.mp3', scores=(0.0, 0.2), probation_since=old, ratings=(0, 8))
    done = review.review(section, 'end')
    assert sorted(done['probation_deleted']) == sorted([skipped, one_star])
    assert done['graduated'] == [four_stars] and library_state.state_of(four_stars) is None


def test_the_judgment_a_users_cycle_stored_is_the_one_used(review_env):
    """With the taste profile's judgment stored (liking, heard), the review
    uses it: a song a listener skips through goes, one kept in their playlist
    graduates, one nobody heard waits, whatever Plex's counts say."""
    review, section, add, data = review_env
    old = time.time() - 40 * 86400
    skipped_through = add('A/B/skipped_through.mp3', scores=(0.3,), probation_since=old)
    kept = add('A/B/kept.mp3', scores=(0.0,), probation_since=old)
    waiting = add('A/B/waiting.mp3', scores=(0.0,), probation_since=old)
    conn = sqlite3.connect(data / 'ann' / 'music_ai.db')
    conn.execute('ALTER TABLE track_scores ADD COLUMN liking REAL')
    conn.execute('ALTER TABLE track_scores ADD COLUMN heard INTEGER')
    for path, liking, heard in ((skipped_through, -0.4, 1), (kept, 0.6, 1), (waiting, 0.0, 0)):
        key = review.plex_tracks_by_path(section)[path].key
        conn.execute('UPDATE track_scores SET liking = ?, heard = ? WHERE track_id = ?', (liking, heard, key))
    conn.commit()
    conn.close()
    done = review.review(section, 'end')
    assert done['probation_deleted'] == [skipped_through]
    assert done['graduated'] == [kept] and done['not_heard_yet'] == [waiting]


def test_a_listeners_judgment():
    import library_review as review
    assert review.judgment(0.0, 0, 0, 0, 0) is None                    # never heard
    assert review.judgment(0.0, 0, 3, 0, 0) == 0.0                     # skipped only
    assert review.judgment(0.34, 1, 0, 2, 1) == 0.0                    # 1★
    assert review.judgment(0.36, 1, 0, 4, 1) == 0.1                    # 2★
    assert review.judgment(0.42, 1, 0, 6, 1) == 0.42                   # 3★: the score
    assert review.judgment(0.2, 1, 0, 8, 1) == review.GRADUATION_SCORE  # 4★


def test_the_review_before_the_nights_downloads_never_ends_probation(review_env):
    review, section, add, _data = review_env
    unplayed = add('A/B/unplayed.mp3', scores=(0.0,), probation_since=time.time() - 40 * 86400)
    review.review(section, 'start')
    assert os.path.exists(unplayed)


def test_low_disk_deletes_soon_to_go_first_then_probation_before_permanent(review_env, monkeypatch):
    review, section, add, _data = review_env
    monkeypatch.setattr(review, 'free_gb', lambda path: 5.0)
    monkeypatch.setattr(review, 'DISK_TARGET_GB', 5.0 + 11 / 1024 ** 3)       # three 5-byte songs' worth
    disliked = add('A/B/disliked.mp3', scores=(0.4,))
    library_state.mark(disliked, library_state.SOON_TO_GO)
    # On probation since tonight's cycles began: the probation bar leaves it to the disk-space order.
    trial = add('A/B/trial.mp3', scores=(0.3,), probation_since=time.time() - 60)
    permanent_low = add('A/B/permanent.mp3', scores=(0.1,))
    permanent_ok = add('A/B/kept.mp3', scores=(0.45,))
    loved = add('A/B/loved.mp3', scores=(0.9,))
    done = review.review(section, 'end')
    # trial: 0.3 − 0.3 penalty = 0.0 goes before the permanent song at 0.1
    assert done['space_deleted'] == [disliked, trial, permanent_low]
    assert os.path.exists(permanent_ok) and os.path.exists(loved)


def test_the_probation_bar_rises_as_free_space_falls():
    import library_review as review
    assert review.probation_bar(400) == review.probation_bar(100) == 0.15
    assert review.probation_bar(55) == 0.3                     # halfway between 100 GB and 10 GB
    assert review.probation_bar(10) == review.probation_bar(2) == 0.45
    assert review.probation_bar(70) < review.probation_bar(40) < review.probation_bar(20)


def test_the_probation_bar_never_reaches_graduation(monkeypatch):
    import library_review as review
    monkeypatch.setattr(review, 'PROBATION_DELETE_SCORE_LOW', 0.9)
    assert review.probation_bar(5) == review.GRADUATION_SCORE


def test_a_filling_disk_ends_probation_for_songs_plenty_of_space_keeps(review_env, monkeypatch):
    """A song played a little (0.3) outlasts probation with plenty of space,
    and goes once the disk fills, before space is low enough for a sweep."""
    review, section, add, data = review_env
    song = add('A/B/played_once.mp3', scores=(0.3,), probation_since=time.time() - 40 * 86400)
    review.review(section, 'end')                              # 100 GB free: bar 0.15
    assert library_state.state_of(song) == library_state.PROBATION
    monkeypatch.setattr(review, 'free_gb', lambda path: 30.0)  # bar 0.38, no space sweep yet
    done = review.review(section, 'end')
    assert done['probation_deleted'] == [song] and done['space_deleted'] == []
    assert not os.path.exists(song) and _blacklisted(data, 'ann') == ['played_once']


def test_nothing_is_deleted_without_lidarr_or_with_auto_delete_off(review_env, monkeypatch):
    review, section, add, _data = review_env
    old = add('A/B/old.mp3', scores=(0.0,), probation_since=time.time() - 40 * 86400, skips=(3,))
    monkeypatch.setattr(review, 'load_lidarr', lambda: (False, None))
    review.review(section, 'end')
    assert os.path.exists(old)
    monkeypatch.setattr(review, 'load_lidarr', lambda: (True, None))
    monkeypatch.setattr(review, 'ENABLE_AUTO_DELETE', False)
    review.review(section, 'end')
    assert os.path.exists(old)


class _Catalog:
    """Lidarr: deletes its own file and stops wanting the album."""

    def __init__(self, fails=False):
        self.fails, self.forgotten = fails, []

    def forget_track_file(self, path):
        if self.fails:
            raise ConnectionError('Lidarr is restarting')
        self.forgotten.append(path)
        os.remove(path)
        return 'Album'


def test_a_full_disk_takes_unloved_songs_from_an_album_lidarr_has(review_env, monkeypatch):
    """Nobody's album has to be complete: the songs people dislike go, the one
    they love stays, and Lidarr is told, or it would fetch them again."""
    review, section, add, data = review_env
    disliked = add('Star/Album (2026)/Star - Album - 01 - Skipped.flac', scores=(0.0,), skips=(4,))
    loved = add('Star/Album (2026)/Star - Album - 02 - Loved.flac', scores=(0.9,))
    lidarr = _Catalog()
    monkeypatch.setattr(review, 'load_lidarr', lambda: (True, lidarr))
    monkeypatch.setattr(review, 'free_gb', lambda path: 1.0)
    assert review.review(section, 'start')['space_deleted'] == [disliked]
    assert lidarr.forgotten == [disliked] and not os.path.exists(disliked) and os.path.exists(loved)
    assert _blacklisted(data, 'ann') == [Path(disliked).stem]


def test_a_song_lidarr_would_fetch_again_is_not_deleted(review_env, monkeypatch):
    review, section, add, data = review_env
    song = add('Star/Album (2026)/Star - Album - 01 - Skipped.flac', scores=(0.0,), skips=(4,))
    monkeypatch.setattr(review, 'load_lidarr', lambda: (True, _Catalog(fails=True)))
    monkeypatch.setattr(review, 'free_gb', lambda path: 1.0)
    assert review.review(section, 'start')['space_deleted'] == []
    assert os.path.exists(song) and _blacklisted(data, 'ann') == []


def test_disliked_songs_go_before_songs_nobody_has_heard(review_env, monkeypatch):
    review, section, add, _data = review_env
    monkeypatch.setattr(review, 'free_gb', lambda path: 5.0)
    monkeypatch.setattr(review, 'DISK_TARGET_GB', 5.0 + 4 / 1024 ** 3)        # one 5-byte song's worth
    unheard = add('A/B/unheard.mp3', scores=(0.0,), probation_since=time.time() - 60,
                  added=time.time() - 200 * 86400)
    disliked = add('A/B/disliked.mp3', scores=(0.0,), skips=(3,))
    assert review.review(section, 'start')['space_deleted'] == [disliked] and os.path.exists(unheard)


def test_a_song_on_an_album_people_like_stays_longer(review_env, monkeypatch):
    """Judged alike, the song on a liked album outlasts the other; a disliked
    song on that same album goes first all the same."""
    review, section, add, _data = review_env
    monkeypatch.setattr(review, 'free_gb', lambda path: 5.0)
    monkeypatch.setattr(review, 'DISK_TARGET_GB', 5.0 + 9 / 1024 ** 3)        # two 5-byte songs' worth
    add('Roh/Liked Album/one.mp3', scores=(0.9,))
    add('Roh/Liked Album/two.mp3', scores=(0.7,))
    on_liked = add('Roh/Liked Album/filler.mp3', scores=(0.1,))
    skipped = add('Roh/Liked Album/skipped.mp3', scores=(0.0,), skips=(3,))
    alone = add('Else/Other Album/filler.mp3', scores=(0.1,))
    assert review.review(section, 'start')['space_deleted'] == [skipped, alone]
    assert os.path.exists(on_liked)


def test_a_liked_album_carries_a_song_over_the_bar_but_not_a_disliked_one(review_env):
    review, section, add, _data = review_env
    old = time.time() - 40 * 86400
    add('Roh/Liked Album/one.mp3', scores=(0.9,))
    played_little = add('Roh/Liked Album/little.mp3', scores=(0.13,), probation_since=old)
    skipped = add('Roh/Liked Album/skipped.mp3', scores=(0.0,), skips=(3,), probation_since=old)
    elsewhere = add('Else/Album/little.mp3', scores=(0.13,), probation_since=old)
    assert sorted(review.review(section, 'end')['probation_deleted']) == sorted([skipped, elsewhere])
    assert os.path.exists(played_little)


def test_the_album_bonus_follows_how_much_of_it_people_like(monkeypatch):
    import library_review as review
    judged = {'a': 0.9, 'b': 0.4, 'c': 0.0, 'd': 0.1}
    assert abs(review.album_bonus('c', judged) - review.ALBUM_WEIGHT * 2 / 3) < 1e-9
    assert review.album_bonus('a', {'a': 0.9}) == 0.0 == review.album_bonus('x', {})


def test_with_space_left_the_nightly_look_at_the_disk_asks_nobody(monkeypatch):
    import library_review as review
    monkeypatch.setattr(review, 'free_gb', lambda path: 168.0)
    monkeypatch.delenv('PLEX_URL', raising=False)
    assert review.main(['--when', 'start']) == 0


# -- the per-user "Soon to go" playlist ---------------------------------------

@pytest.fixture
def analyzer(library, monkeypatch):
    import app
    albums, _state = library
    monkeypatch.setattr(app, 'ALBUM_DIR', str(albums))
    a = app.MusicAIAnalyzer.__new__(app.MusicAIAnalyzer)
    a.plex = None
    return a, albums


def _plex_track(key, path, rating=None):
    return SimpleNamespace(key=f'/library/metadata/{key}', ratingKey=key, userRating=rating, skipCount=0,
                           title=str(key), media=[SimpleNamespace(parts=[SimpleNamespace(file=path)])])


def test_a_soon_to_go_song_rated_four_stars_is_rescued(analyzer):
    a, albums = analyzer
    loved, doomed = _song(albums, 'A/B/loved.mp3'), _song(albums, 'A/B/doomed.mp3')
    for p in (loved, doomed):
        library_state.mark(p, library_state.SOON_TO_GO)
    tracks = {loved: _plex_track(1, loved, rating=8.0), doomed: _plex_track(2, doomed, rating=2.0)}
    a._tracks_by_path = (time.time(), tracks)
    created = []
    a.plex = SimpleNamespace(playlists=lambda: [], createPlaylist=lambda title, items: created.append((title, items)))
    a.refresh_soon_to_go_playlist()
    assert library_state.state_of(loved) is None
    assert created == [('Soon to go', [tracks[doomed]])]
