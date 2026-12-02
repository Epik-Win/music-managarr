"""What a cycle picks and what it downloads for it: the judgments that pick
it, the listener's own ratings only, and a download that is the song asked
for or nothing."""
import sqlite3
from collections import Counter
from types import SimpleNamespace

import pytest

import downloader as downloads
import taste
from downloader import Downloader


# -- the listener's judgments ----------------------------------------------------

TRACK_SCORES = ('CREATE TABLE track_scores (track_id TEXT PRIMARY KEY, title TEXT, artist TEXT, album TEXT, '
                'album_key TEXT, album_rating REAL, score REAL, view_count INTEGER, skip_count INTEGER, '
                'last_played INTEGER, date_added INTEGER, rating INTEGER, genre TEXT DEFAULT \'Unknown\', '
                'created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, '
                'liking REAL, heard INTEGER)')


@pytest.fixture
def analyzer(tmp_path, monkeypatch):
    import app
    db = str(tmp_path / 'music_ai.db')
    conn = sqlite3.connect(db)
    conn.execute(TRACK_SCORES)
    conn.commit()
    conn.close()
    monkeypatch.setattr(app, 'DB_PATH', db)
    a = app.MusicAIAnalyzer.__new__(app.MusicAIAnalyzer)
    a.db = db
    return a


def _rows(db):
    return sqlite3.connect(db).execute('SELECT track_id, score, liking, heard FROM track_scores ORDER BY track_id').fetchall()


def test_judgments_reach_the_songs_stored_under_their_plex_key(analyzer):
    conn = sqlite3.connect(analyzer.db)
    conn.executemany('INSERT INTO track_scores (track_id, title, score) VALUES (?, ?, 0)',
                     [('/library/metadata/101', 'One'), ('/library/metadata/102', 'Two')])
    conn.commit()
    profile = SimpleNamespace(lasting={'101': 0.8, '102': -0.4}, songs={}, heard={'101', '102'})
    assert analyzer.store_likings(profile) == 2
    assert _rows(analyzer.db) == [('/library/metadata/101', 0.8, 0.8, 1), ('/library/metadata/102', 0.0, -0.4, 1)]


def test_reading_the_library_again_keeps_the_stored_judgment(analyzer):
    track = SimpleNamespace(key='/library/metadata/101')
    analyzer.get_all_tracks = lambda: [track]
    features = {'track_id': '/library/metadata/101', 'title': 'One', 'artist': 'Rook Avenue', 'album': 'A',
                'album_key': '/library/metadata/90', 'album_rating': None, 'view_count': 3, 'skip_count': 0,
                'last_played': 0, 'date_added': 0, 'rating': 0, 'genre': 'Pop'}
    analyzer.extract_track_features = lambda t: dict(features)
    analyzer.calculate_engagement_score = lambda f: 0.2
    analyzer.analyze_all_tracks()
    analyzer.store_likings(SimpleNamespace(lasting={'101': 0.7}, songs={}, heard={'101'}))
    features['view_count'] = 4
    analyzer.analyze_all_tracks()                 # the next cycle reads the library before judging again
    track_id, score, liking, heard = _rows(analyzer.db)[0]
    assert (liking, heard, score) == (0.7, 1, 0.2)
    assert sqlite3.connect(analyzer.db).execute('SELECT view_count FROM track_scores').fetchone() == (4,)


def test_a_critics_rating_is_never_the_listeners(analyzer):
    album = SimpleNamespace(genre='Rock', userRating=None, rating=9.0)
    analyzer._fetch_plex_item_cached = lambda key: album
    track = SimpleNamespace(viewCount=1, skipCount=0, lastViewedAt=None, userRating=None, rating=8.0,
                            duration=200000, year=2001, originalTitle=None, grandparentTitle='Rook Avenue',
                            addedAt=None, parentKey='/library/metadata/90', parentTitle='Shore',
                            grandparentKey='/library/metadata/80', key='/library/metadata/101', title='Tide',
                            parentRating=9.0)
    features = analyzer.extract_track_features(track)
    assert features['rating'] == 0 and features['album_rating'] is None

    album.userRating = 10.0                       # the listener's own 5★
    track.userRating = 6.0
    features = analyzer.extract_track_features(track)
    assert features['rating'] == 6.0 and features['album_rating'] == 10.0


# -- a taste from the songs heard through ------------------------------------------

def _song(i, artist, plays=0, rating=0.0):
    return taste.Song(key=str(i), artist=artist, title=f"song {i}", plays=plays, rating=rating,
                      last_played=1.0e9 if plays else 0.0)


def test_a_listener_who_hears_songs_through_once_has_a_taste(monkeypatch):
    now = 1.0e9 + 3600
    songs = [_song(i, f"Artist {i % 6}", plays=1) for i in range(12)] + [_song(99, 'Artist 0')]
    p = taste.build('u', songs, now=now)
    assert not p.loved and len(p.liked) == 12 and p.ready()
    assert len(p.seeds) == 12 and all(s.plays for s in p.seeds)


def test_loved_songs_are_seeds_before_liked_ones(monkeypatch):
    monkeypatch.setattr(taste, 'SEEDS', 3)
    now = 1.0e9 + 3600
    songs = [_song(i, f"Artist {i}", plays=1) for i in range(5)] + [_song(10, 'Loved One', rating=10)]
    p = taste.build('u', songs, now=now)
    assert [s.artist for s in p.seeds][0] == 'Loved One' and len(p.seeds) == 3


def test_an_unknown_taste_takes_every_chart_in_turn_without_repeats():
    tracks = ([{'artist': f"Lead {i}", 'title': f"hit {i}", 'reason': f"From popular playlist: First #{i}"}
               for i in range(6)]
              + [{'artist': 'Lead 0', 'title': 'hit 0', 'reason': 'From popular playlist: First'}]
              + [{'artist': f"Other {i}", 'title': f"song {i}", 'reason': 'From popular playlist: Second'}
                 for i in range(3)])
    picked = taste.cold_start(None, taste.chart_candidates(tracks, taste.POPULAR_PLAYLIST), 6)
    assert [t['title'] for t in picked] == ['hit 0', 'song 0', 'hit 1', 'song 1', 'hit 2', 'song 2']


def test_an_unknown_taste_still_puts_the_artists_already_liked_first():
    p = taste.build('u', [_song(1, 'Rook Avenue', plays=1)], now=1.0e9 + 3600)
    assert not p.ready()
    tracks = [{'artist': 'Stranger', 'title': 'a', 'reason': 'Chart'},
              {'artist': 'Rook Avenue', 'title': 'b', 'reason': 'Chart'},
              {'artist': 'Rook Avenue', 'title': 'c', 'reason': 'Chart'},
              {'artist': 'Rook Avenue', 'title': 'd', 'reason': 'Chart'}]
    picked = taste.cold_start(p, taste.chart_candidates(tracks, taste.TRENDING), 10, Counter())
    assert [t['title'] for t in picked] == ['b', 'c', 'a']          # two per artist


# -- names and the library ----------------------------------------------------------

def _dl(known=()):
    d = Downloader.__new__(Downloader)
    d.app_mod = SimpleNamespace()
    d._is_known_artist = lambda name: name in known
    return d


def test_a_credit_list_is_never_swapped_with_a_title_that_is_also_an_artist():
    d = _dl(known={'Glass Hour', 'Mara Vale', 'Paper Moons', 'Ivy Lane'})
    assert d._clean_request_names('Mara Vale, Juno Pike', 'Glass Hour') == ('Mara Vale, Juno Pike', 'Glass Hour')
    assert d._clean_request_names('Ivy Lane & Otto Grey', 'Paper Moons') == ('Ivy Lane & Otto Grey', 'Paper Moons')
    assert downloads.lead_artist('Mara Vale, Juno Pike feat. Sol') == 'Mara Vale'


@pytest.fixture
def library(tmp_path):
    root = tmp_path / 'albums'
    tags = {}

    def add(folder_artist, album, name, artist=None, title=None):
        folder = root / folder_artist / album
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_bytes(b'')
        tags[str(path)] = (artist, title)
        return str(path)
    d = _dl()
    d._extract_artist_title_from_file = lambda path: tags.get(path, (None, None))
    return d, root, add


def test_a_song_of_the_same_name_by_another_artist_is_not_already_here(library):
    d, root, add = library
    add('Lena Frost', 'CiCi', 'Lena Frost - CiCi - 13 - Forever.mp3', 'Lena Frost', 'Forever')
    assert d._find_existing_track('Kai Rowan', 'Forever', str(root)) is None
    assert d._find_existing_track('Lena Frost', 'Forever', str(root)).endswith('13 - Forever.mp3')


def test_another_version_is_not_already_here(library):
    d, root, add = library
    add('Rook Avenue', 'Tide', 'Tide (Sol Remix).mp3', 'Rook Avenue', 'Tide (Sol Remix)')
    assert d._find_existing_track('Rook Avenue', 'Tide (feat. Sol)', str(root)) is None
    assert d._find_existing_track('Rook Avenue', 'Tide (Sol Remix)', str(root)) is not None


def test_one_credited_artist_or_the_folder_is_enough(library):
    d, root, add = library
    add('Mara Vale', 'Glass', 'Glass Hour.mp3', 'Mara Vale', 'Glass Hour')
    add('Kai Rowan', 'Night', 'Forever.mp3')                       # no tags: its folder names the artist
    assert d._find_existing_track('Mara Vale, Juno Pike', 'Glass Hour', str(root)) is not None
    assert d._find_existing_track('Kai Rowan', 'Forever (Radio Edit)', str(root)) is not None


# -- a pick is the song or nothing -------------------------------------------------------

def _choose(d, choice, confidence):
    d._ai_rank_candidates = lambda artist, title, candidates, context: (choice, confidence)
    return d._choose_or_ask('Kai Rowan', 'Under The Sun', [choice], None, 'Deezer')


def test_a_pick_is_never_a_guess():
    other = {'artist': 'Lena Frost', 'title': 'Under The Sun', 'duration': 475}
    right = {'artist': 'Kai Rowan', 'title': 'Under the Sun (Remastered)', 'duration': 240}
    with downloads.picking():
        assert _choose(_dl(), other, 0.9) is None          # another artist's song of that name
        assert _choose(_dl(), right, 0.3) is None          # only a guess
        assert _choose(_dl(), right, 0.8) is right
    assert _choose(_dl(), other, 0.9) is other            # a request with nobody to ask keeps the AI's pick


def test_a_deezer_result_for_a_pick_is_the_song_or_nothing():
    def track(artist, title):
        return {'ART_NAME': artist, 'SNG_TITLE': title, 'VERSION': '', 'DURATION': 200, 'ALB_TITLE': 'X'}
    near = track('Kim Rowe', 'Under The Sun')                 # close enough a name to be searched, not the artist
    dz = SimpleNamespace(gw=SimpleNamespace(search_music=lambda q, type, limit: {'data': [near, track('Kim Rowe', 'Under The Sea')]}))
    d = _dl()
    d._ai_rank_candidates = lambda artist, title, candidates, context: (candidates[0], 0.9)
    pick = lambda: d._deemix_pick_track(dz, 'Kai Rowan - Under The Sun', None, 'Kai Rowan', 'Under The Sun')
    assert pick() is near                                    # a request with nobody to ask: the AI's pick
    with downloads.picking():
        assert pick() is None                                # a pick: nothing, the next source is tried
    exact = track('Kai Rowan', 'Under The Sun')
    dz.gw.search_music = lambda q, type, limit: {'data': [near, exact]}
    with downloads.picking():
        assert pick() is exact


@pytest.fixture
def picks(tmp_path, monkeypatch):
    import app
    import downloader_manager
    import library_state
    db = str(tmp_path / 'music_ai.db')
    conn = sqlite3.connect(db)
    conn.execute('CREATE TABLE temp_downloads (id INTEGER PRIMARY KEY AUTOINCREMENT, artist TEXT, track_title TEXT, '
                 'file_path TEXT, reason TEXT, confidence REAL, status TEXT, is_trending BOOLEAN, '
                 'created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)')
    conn.commit()
    conn.close()
    monkeypatch.setattr(app, 'DB_PATH', db)
    monkeypatch.setattr(app, 'TEMP_DOWNLOAD_DIR', str(tmp_path / 'albums'))
    monkeypatch.setattr(app, 'check_if_track_exists', lambda artist, title: (False, None, 0))
    marked, seen = [], []
    monkeypatch.setattr(library_state, 'mark', lambda path, state, since=None: marked.append(path) or True)

    class Fake:
        def download_track(self, artist, title, **kw):
            seen.append(downloads._PICKING.get())
            if title == 'here already':
                return {'success': True, 'file_path': '/music/albums/X/here.mp3', 'download_tool': 'none'}
            return {'success': True, 'file_path': f"/music/albums/{artist}/{title}.mp3", 'download_tool': 'deemix'}
    monkeypatch.setattr(downloader_manager, 'get_downloader', lambda owner: Fake())
    a = app.MusicAIAnalyzer.__new__(app.MusicAIAnalyzer)
    a.cycle_downloads, a.plex = [], None
    a.is_blacklisted = lambda artist, title: False
    return a, db, marked, seen


def test_a_pick_already_in_the_library_is_passed_over(picks):
    a, db, marked, seen = picks
    recs = [{'artist': 'Kai Rowan', 'title': t, 'type': 'song', 'source': taste.SIMILAR_SONG, 'reason': 'r',
             'confidence': 0.9} for t in ('here already', 'new one')]
    done = a.download_recommended_music(recs, preference_confidence=0.0, playlist='similar', limit=2)
    assert [d['file_path'] for d in done] == ['/music/albums/Kai Rowan/new one.mp3']
    assert marked == ['/music/albums/Kai Rowan/new one.mp3'] and seen == [True, True]
    assert sqlite3.connect(db).execute('SELECT title FROM picks').fetchall() == [('new one',)]


def test_a_request_already_in_the_library_is_done(picks):
    a, db, marked, seen = picks
    rec = {'artist': 'Kai Rowan', 'title': 'here already', 'type': 'song', 'reason': 'Discord song request from u'}
    done = a.download_recommended_music([rec], preference_confidence=0.85, target_dir='/music/albums')
    assert [d['file_path'] for d in done] == ['/music/albums/X/here.mp3'] and marked == [] and seen == [False]
