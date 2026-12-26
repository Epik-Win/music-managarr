"""Only the users' followed artists may be monitored in Lidarr."""
import json
import sqlite3
from types import SimpleNamespace

import app


def _rotation_db(path, ids):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE lidarr_followed_artists '
                 '(artist_name TEXT, foreign_artist_id TEXT, lidarr_artist_id INTEGER)')
    conn.executemany('INSERT INTO lidarr_followed_artists VALUES (?, ?, ?)',
                     [(f'a{i}', f'f{i}', i) for i in ids])
    conn.commit()
    conn.close()


class FakeLidarr:
    def __init__(self, artists, folders):
        self.artists = artists
        self.folders = folders
        self.edits = []
        self.folder_puts = []

    def get(self, url, headers=None, timeout=None):
        body = self.folders if url.endswith('/rootfolder') else self.artists
        return SimpleNamespace(json=lambda: json.loads(json.dumps(body)), status_code=200)

    def put(self, url, headers=None, json=None, timeout=None):
        if url.endswith('/artist/editor'):
            self.edits.append(json)
        else:
            self.folder_puts.append(json)
        return SimpleNamespace(status_code=202)


def _setup(tmp_path, monkeypatch, lidarr):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    mapping = tmp_path / 'map.json'
    mapping.write_text(json.dumps({'alice_d': 'alice', 'bob_d': 'bob'}))
    monkeypatch.setenv('WIZARR_MAPPING_FILE', str(mapping))
    monkeypatch.setattr(app, 'LIDARR_URLS', ['http://lidarr'])
    monkeypatch.setattr(app, 'LIDARR_API_KEYS', ['key'])
    monkeypatch.setattr(app.requests, 'get', lidarr.get)
    monkeypatch.setattr(app.requests, 'put', lidarr.put)
    return app.MusicAIAnalyzer.__new__(app.MusicAIAnalyzer)


def test_everything_outside_the_top_lists_is_unmonitored(tmp_path, monkeypatch):
    # alice follows 1 and 2, bob follows 3. Lidarr auto-added 4 and 5 monitored,
    # and 3 had been unmonitored by hand.
    _rotation_db(tmp_path / 'alice' / 'music_ai.db', [1, 2])
    _rotation_db(tmp_path / 'bob' / 'music_ai.db', [3])
    lidarr = FakeLidarr(
        artists=[{'id': i, 'monitored': i != 3} for i in (1, 2, 3, 4, 5)],
        folders=[{'id': 1, 'path': '/music/albums', 'defaultMonitorOption': 'all',
                  'defaultNewItemMonitorOption': 'all'}],
    )
    analyzer = _setup(tmp_path, monkeypatch, lidarr)

    assert analyzer.enforce_top_artist_monitoring() == 2
    off = next(e for e in lidarr.edits if e['monitored'] is False)
    on = next(e for e in lidarr.edits if e['monitored'] is True)
    assert sorted(off['artistIds']) == [4, 5] and off['monitorNewItems'] == 'none'
    assert on['artistIds'] == [3] and on['monitorNewItems'] == 'new'
    # New artists found in the root folder are then added unmonitored.
    assert lidarr.folder_puts[0]['defaultMonitorOption'] == 'none'
    assert lidarr.folder_puts[0]['defaultNewItemMonitorOption'] == 'none'


def test_nothing_changes_when_already_compliant(tmp_path, monkeypatch):
    _rotation_db(tmp_path / 'alice' / 'music_ai.db', [1])
    lidarr = FakeLidarr(
        artists=[{'id': 1, 'monitored': True}, {'id': 2, 'monitored': False}],
        folders=[{'id': 1, 'defaultMonitorOption': 'none', 'defaultNewItemMonitorOption': 'none'}],
    )
    analyzer = _setup(tmp_path, monkeypatch, lidarr)
    assert analyzer.enforce_top_artist_monitoring() == 0
    assert lidarr.edits == [] and lidarr.folder_puts == []


def test_an_unreadable_top_list_blocks_enforcement(tmp_path, monkeypatch):
    # A broken database must not be read as "no top artists" and unmonitor all.
    bad = tmp_path / 'alice' / 'music_ai.db'
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b'not a sqlite database' * 50)
    lidarr = FakeLidarr(artists=[{'id': 1, 'monitored': True}], folders=[])
    analyzer = _setup(tmp_path, monkeypatch, lidarr)
    assert analyzer.enforce_top_artist_monitoring() is None
    assert lidarr.edits == []


def test_user_without_a_rotation_table_is_simply_empty(tmp_path, monkeypatch):
    (tmp_path / 'bob').mkdir()
    sqlite3.connect(tmp_path / 'bob' / 'music_ai.db').close()
    _rotation_db(tmp_path / 'alice' / 'music_ai.db', [1])
    lidarr = FakeLidarr(artists=[{'id': 1, 'monitored': True}, {'id': 9, 'monitored': True}],
                        folders=[])
    analyzer = _setup(tmp_path, monkeypatch, lidarr)
    assert analyzer.enforce_top_artist_monitoring() == 1


def test_lidarr_album_path_never_follows_or_searches_a_whole_artist():
    from downloader import LidarrClient
    client = LidarrClient.__new__(LidarrClient)
    sent = []
    client._request = lambda path, method='GET', params=None, json_payload=None: (
        sent.append((path, json_payload)) or ({'id': 42} if path == '/api/v1/artist' and method == 'POST' else [])
    )
    client._add_artist_to_library({'artistName': 'X', 'foreignArtistId': 'abc'})
    payload = sent[-1][1]
    assert payload['monitored'] is False
    assert payload['addOptions'] == {'monitor': 'none', 'searchForMissingAlbums': False}

    # No matching album: no artist-wide search is issued.
    sent.clear()
    client._ensure_artist_in_library = lambda artist: 7
    assert client.download_album('X', 'Missing Album') is False
    assert not any(path == '/api/v1/command' for path, _ in sent)


def test_one_lidarr_follows_every_users_top_artists():
    from lidarr_catalog import lidarr_for_user
    one = [('http://lidarr', 'key')]
    assert lidarr_for_user(0, one) == lidarr_for_user(3, one) == one[0]
    two = [('http://a', 'ka'), ('http://b', 'kb')]
    assert lidarr_for_user(1, two) == two[1] and lidarr_for_user(3, two) == two[0]
    assert lidarr_for_user(0, []) is None


def test_an_artist_another_user_follows_stays_monitored_when_this_user_drops_it(tmp_path, monkeypatch):
    lidarr = FakeLidarr(artists=[], folders=[])
    analyzer = _setup(tmp_path, monkeypatch, lidarr)
    _rotation_db(tmp_path / 'alice' / 'music_ai.db', [1, 2])        # alice follows a1, a2
    _rotation_db(tmp_path / 'bob' / 'music_ai.db', [1])             # bob follows a1 too
    monkeypatch.setattr(app, 'DB_PATH', str(tmp_path / 'alice' / 'music_ai.db'))
    monkeypatch.setattr(app, 'APP_USER_NAME', 'alice')
    analyzer.get_recency_weighted_top_artists = lambda **kw: [('a3', 9, 0, 0.9, 0)]
    analyzer._lidarr_find_artist = lambda name, url, headers: None
    unmonitored = []
    analyzer._lidarr_unmonitor_artist = lambda name, lid, fid, url, headers: unmonitored.append(name) or True
    stats = analyzer.sync_top_artists_to_lidarr(top_n=1, user_index=0)
    assert unmonitored == ['a2']                                     # a1 stays monitored for bob
    assert stats['evicted'] == 2                                     # both leave alice's rotation
    left = [r[0] for r in sqlite3.connect(tmp_path / 'alice' / 'music_ai.db').execute(
        'SELECT artist_name FROM lidarr_followed_artists')]
    assert left == []


def _full_rotation_db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE lidarr_followed_artists (artist_name TEXT PRIMARY KEY, foreign_artist_id TEXT, '
                 'lidarr_artist_id INTEGER, artist_score REAL, recent_listen_count INTEGER, '
                 'followed_at TIMESTAMP, last_updated TIMESTAMP)')
    conn.commit()
    conn.close()


def _taste(favourites):
    """A taste profile whose favourites are the given (name, liking, lately)."""
    import taste
    profile = taste.Profile(user='alice')
    for name, liking, lately in favourites:
        key = taste.artist_key(name)
        profile.artists[key] = liking
        profile.lately[key] = lately
        profile.names[key] = name
    profile.songs = {str(i): 1.0 for i in range(taste.MIN_LOVED)}
    return profile


def test_the_rotation_follows_the_tastes_favourites(tmp_path, monkeypatch):
    lidarr = FakeLidarr(artists=[], folders=[])
    analyzer = _setup(tmp_path, monkeypatch, lidarr)
    _full_rotation_db(tmp_path / 'alice' / 'music_ai.db')
    monkeypatch.setattr(app, 'DB_PATH', str(tmp_path / 'alice' / 'music_ai.db'))
    monkeypatch.setattr(app, 'APP_USER_NAME', 'alice')
    monkeypatch.setattr(app, 'TOP_ARTISTS_PER_GROUP', 2)
    analyzer.taste = _taste([('Played Lately', 0.6, 1.0), ('Loved Long Ago', 0.9, 0.4),
                             ('Barely Liked', 0.2, 1.0)])
    analyzer.get_recency_weighted_top_artists = lambda **kw: [('Recent Plays Only', 9, 0, 0.9, 0)]
    analyzer._lidarr_find_artist = lambda name, url, headers: {'foreignArtistId': name}
    analyzer._lidarr_add_or_monitor_artist = lambda name, data, url, headers: (name, 1)
    stats = analyzer.sync_top_artists_to_lidarr(top_n=2, user_index=0)
    # 0.6 × 1.0 played lately ranks above 0.9 × 0.4; 0.2 is not a favourite.
    assert stats['top_artists'] == ['Played Lately', 'Loved Long Ago']
    assert stats['added'] == 2


def test_the_rotation_uses_recent_listening_while_the_taste_is_unknown(tmp_path, monkeypatch):
    lidarr = FakeLidarr(artists=[], folders=[])
    analyzer = _setup(tmp_path, monkeypatch, lidarr)
    _full_rotation_db(tmp_path / 'alice' / 'music_ai.db')
    monkeypatch.setattr(app, 'DB_PATH', str(tmp_path / 'alice' / 'music_ai.db'))
    monkeypatch.setattr(app, 'APP_USER_NAME', 'alice')
    analyzer.taste = None
    analyzer.get_recency_weighted_top_artists = lambda **kw: [('Recent Plays Only', 9, 0, 0.9, 0)]
    analyzer._lidarr_find_artist = lambda name, url, headers: {'foreignArtistId': name}
    analyzer._lidarr_add_or_monitor_artist = lambda name, data, url, headers: (name, 1)
    assert analyzer.sync_top_artists_to_lidarr(top_n=2, user_index=0)['top_artists'] == ['Recent Plays Only']


def test_popular_playlist_songs_arrive_on_probation(monkeypatch):
    analyzer = app.MusicAIAnalyzer.__new__(app.MusicAIAnalyzer)
    analyzer.taste = None
    analyzer.get_popular_spotify_playlists = lambda limit: [
        {'name': 'Hits', 'tracks': [{'artist': 'Some Artist', 'name': 'Some Song', 'album': 'Some Album'}]}]
    analyzer.without_disliked_artists = lambda recs, label: recs
    calls = []
    analyzer.download_recommended_music = lambda recs, **kw: calls.append(kw) or recs
    monkeypatch.setattr(app, '_push_cycle_status', lambda *a, **k: None)
    stats = {'downloads': {}, 'errors': {'list': []}}
    app._stage_popular_playlists(analyzer, stats)
    # No target folder: download_recommended_music marks MusicAI's own picks as on probation.
    assert calls and not calls[0].get('target_dir')
    assert stats['downloads']['user_playlists'] == 1


def _grouped(monkeypatch, per_group=1):
    import taste
    monkeypatch.setattr(taste, 'MIN_LOVED', 1)
    monkeypatch.setattr(app, 'TOP_ARTISTS_PER_GROUP', per_group)
    songs = []
    for artist, genre, n in (('R1', 'Rap', 12), ('R2', 'Rap', 11), ('R3', 'Rap', 10), ('R4', 'Rap', 9),
                             ('B1', 'Rock', 10), ('B2', 'Rock', 9), ('C1', 'Classical', 10)):
        songs += [taste.Song(key=f'{artist}{i}', artist=artist, title=f't{i}', rating=10, genres=(genre,))
                  for i in range(n)]
    analyzer = app.MusicAIAnalyzer.__new__(app.MusicAIAnalyzer)
    analyzer.taste = taste.build('u', songs)
    return analyzer


def test_one_favourite_of_each_taste_group_is_followed(monkeypatch):
    assert [a[0] for a in _grouped(monkeypatch).get_taste_top_artists()] == ['R1', 'B1', 'C1']
    assert [a[0] for a in _grouped(monkeypatch, 3).get_taste_top_artists()] == ['R1', 'R2', 'R3', 'B1', 'B2', 'C1']


def test_a_favourite_nobody_can_follow_leaves_the_place_to_the_next(monkeypatch):
    analyzer = _grouped(monkeypatch)
    analyzer._can_follow = lambda name: name not in ('R1', 'C1')
    assert [a[0] for a in analyzer.get_taste_top_artists()] == ['R2', 'B1']


def test_a_name_neither_deezer_nor_lidarr_knows_by_its_songs_cannot_be_followed(monkeypatch):
    analyzer = _grouped(monkeypatch)
    monkeypatch.setattr(app, '_lidarr_for_user', lambda index: ('http://lidarr', 'key'))
    analyzer._lidarr_find_artist = lambda name, url, headers: {'artistName': 'Main Name'} if name == 'Alias' else None
    analyzer._deezer_artist = lambda name: (None, True)
    assert analyzer._can_follow('Alias') and not analyzer._can_follow('Some Anime OST')
    analyzer._deezer_artist = lambda name: (None, False)             # Deezer didn't answer: not a no
    assert analyzer._can_follow('Some Anime OST')


def test_an_artist_is_looked_up_by_their_songs_here_and_their_deezer_page(monkeypatch):
    import following
    analyzer = _grouped(monkeypatch)
    asked = []
    analyzer._deezer_artist = lambda name: (7, True)
    monkeypatch.setattr(following.Lidarr, 'find',
                        lambda self, name, titles, deezer_id: asked.append((name, titles, deezer_id)) or None)
    assert analyzer._lidarr_find_artist('R1', 'http://lidarr', {'X-Api-Key': 'key'}) is None
    analyzer._lidarr_find_artist('R1', 'http://lidarr', {'X-Api-Key': 'key'})
    assert len(asked) == 1 and asked[0][0] == 'R1' and asked[0][2] == 7
    assert set(asked[0][1]) >= {f't{i}' for i in range(12)}


def test_followed_artists_bring_their_recent_songs_the_library_lacks(monkeypatch):
    import following
    import taste
    analyzer = _grouped(monkeypatch)
    analyzer._deezer_artist = lambda name: (7 if name == 'R1' else None, True)
    seen = {}

    def recent(artist_id, name, limit, owned):
        seen.update(id=artist_id, limit=limit, owned=owned('R1', 't1'), new=owned('R1', 'Brand New'))
        return [{'artist': name, 'title': 'Brand New', 'album': 'Single', 'released': '2026-12-10'}]
    monkeypatch.setattr(following, 'recent_songs', recent)
    got = []
    analyzer.download_recommended_music = lambda recs, **kw: got.append((recs, kw)) or recs
    assert analyzer.download_recent_songs(['R1', 'Not on Deezer']) == 1
    assert seen == {'id': 7, 'limit': following.SONGS_PER_ARTIST, 'owned': True, 'new': False}
    recs, kw = got[0]
    assert recs[0]['source'] == taste.NEW_RELEASE and 'target_dir' not in kw       # on probation like any pick


