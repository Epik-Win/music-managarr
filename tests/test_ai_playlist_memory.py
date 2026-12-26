"""An AI playlist its owner deleted didn't suit them: it counts against their taste."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import ai_playlist
import ai_playlist_memory as mem
import taste


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    return tmp_path


def _track(key, artist, title='x', rating=None, plays=0):
    return SimpleNamespace(ratingKey=key, title=title, grandparentTitle=artist, originalTitle=None,
                           userRating=rating, viewCount=plays, parentRatingKey='a', parentTitle='Album')


def _server(*titles):
    return SimpleNamespace(playlists=lambda: [SimpleNamespace(title=t) for t in titles])


def test_a_playlist_gone_from_the_account_was_deleted_by_its_owner():
    mem.remember('Ann', 'AI: rainy day', 'rainy day', [_track(1, 'Ilo Marsh'), _track(2, 'Ilo Marsh'), _track(3, 'Sora')])
    mem.remember('ann', 'AI: road trip', 'road trip', [_track(4, 'Nuri')])
    assert mem.notice_deleted('ann', _server('AI: road trip', 'Mine')) == ['AI: rainy day']
    assert mem.notice_deleted('ann', _server('AI: road trip')) == []                  # noted once
    assert mem.dismissed_songs('ANN') == {'1', '2', '3'}
    assert mem.deleted_requests('ann') == [('rainy day', ['Ilo Marsh', 'Sora'])]


def test_one_deleted_by_musicai_says_nothing():
    mem.remember('ann', 'AI: rainy day', 'rainy day', [_track(1, 'Ilo Marsh')])
    mem.forget('AI: rainy day', ['Ann'])
    assert mem.notice_deleted('ann', _server()) == [] and mem.dismissed_songs('ann') == set()


def test_its_songs_count_against_the_taste_unless_rated_or_played_on():
    song = lambda **kw: taste.Song(key='1', artist='A', title='T', **kw)
    dismissed = taste.Signals(dismissed=True)
    assert taste.liking(0, song(), dismissed) < 0 < taste.liking(0, song(), taste.Signals(kept=True))
    assert taste.liking(0, song(rating=8), dismissed) == taste.liking(0, song(rating=8))
    played = song(plays=6, last_played=1)
    assert taste.liking(6, played, dismissed) > 0


def test_the_profile_reads_them_and_counts_them_as_heard():
    songs = [taste.Song(key='1', artist='Ilo Marsh', title='One'), taste.Song(key='2', artist='Ilo Marsh', title='Two')]
    p = taste.build('ann', songs, dismissed={'1'})
    assert p.songs['1'] < 0 == p.songs['2'] and '1' in p.heard and '2' not in p.heard


def _library(data, liking):
    folder = data / 'Ann'
    folder.mkdir()
    import sqlite3
    conn = sqlite3.connect(folder / 'music_ai.db')
    conn.execute('CREATE TABLE track_scores (track_id TEXT, liking REAL)')
    conn.executemany('INSERT INTO track_scores VALUES (?, ?)', [(f'/library/metadata/{k}', v) for k, v in liking.items()])
    conn.commit()
    conn.close()
    (folder / 'taste.json').write_text(json.dumps({'groups': [
        {'group': 'Rock & pop', 'share': 0.6, 'top_artists': ['Sora Vale']}], 'favourite_artists': ['Sora Vale']}))
    tracks = [_track(1, 'Ilo Marsh'), _track(2, 'Ilo Marsh'), _track(3, 'Sora Vale'), _track(4, 'Sora Vale'),
              _track(5, 'Nuri Teal', rating=8), _track(6, 'Nuri Teal')]
    return SimpleNamespace(searchArtists=lambda: [], searchAlbums=lambda: [], searchTracks=lambda: tracks)


def test_a_listener_s_playlist_starts_from_their_taste_without_what_they_dislike(data):
    section = _library(data, {1: -0.4, 2: 0.0, 3: 0.9, 4: 0.5, 5: -0.2, 6: 0.0})
    mem.remember('ann', 'AI: rainy day', 'rainy day', [_track(6, 'Nuri Teal'), _track(5, 'Nuri Teal')])
    mem.notice_deleted('ann', _server())
    liking, brief = ai_playlist.listener_taste('ann')
    artists = ai_playlist.catalogue(section, None, liking, mem.dismissed_songs('ann'))
    assert [(a.name, [t.ratingKey for t in a.tracks]) for a in artists] == [
        ('Sora Vale', [3, 4]), ('Ilo Marsh', [2]), ('Nuri Teal', [5])]           # 5 rated 4★: stays all the same
    assert 'Rock & pop 60% (Sora Vale)' in brief and '"rainy day" (Nuri Teal)' in brief


def test_the_ai_is_told_and_the_playlist_is_remembered(data, monkeypatch):
    section = _library(data, {3: 0.9, 4: 0.5})
    asked = []

    def ask(system, prompt, temperature=0.4):
        asked.append(prompt)
        return {'artists': [1]} if 'Choose the artists' in prompt else {'songs': [1, 2]}
    monkeypatch.setattr(ai_playlist, 'ask', ask)
    monkeypatch.setattr(ai_playlist, 'MIN_SONGS', 2)
    monkeypatch.setattr(ai_playlist, 'read_wish', lambda description, countries: ai_playlist.Wish())
    saved = []
    server = SimpleNamespace(playlists=lambda: [], createPlaylist=lambda title, items: saved.append(items) or
                             SimpleNamespace(title=title, summary='', editSummary=lambda text: None))
    result = ai_playlist.make(server, section, 'calm evening', 2, user='Ann')
    assert result['ok'] and all('Rock & pop 60%' in p and 'Fit the request first' in p for p in asked)
    assert mem.notice_deleted('ann', _server()) == ['AI: calm evening']
