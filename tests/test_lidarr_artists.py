"""lidarr_artists: Lidarr downloads from the pinned artists and nobody else."""
import copy
from types import SimpleNamespace

import pytest

import app
import lidarr_artists

ARTIST = 'id-composer'


class FakeLidarr:
    """Lidarr's API: one artist with an old album, a single and an announced one."""

    def __init__(self, artists=None, refresh='completed'):
        self.artists = artists if artists is not None else [
            {'id': 5, 'artistName': '空谷 宙', 'foreignArtistId': ARTIST, 'monitored': True, 'monitorNewItems': 'all',
             'metadataProfileId': 1, 'rootFolderPath': '/music/albums', 'path': '/music/albums/Sora Vale',
             'statistics': {'trackFileCount': 0}}]
        self.albums = [{'id': 50, 'title': 'Old', 'releaseDate': '2004-01-01T00:00:00Z', 'monitored': True, 'statistics': {}},
                       {'id': 51, 'title': 'Single', 'releaseDate': '2020-12-01T00:00:00Z', 'monitored': False, 'statistics': {}},
                       {'id': 52, 'title': 'Here', 'releaseDate': '2010-12-01T00:00:00Z', 'monitored': False,
                        'statistics': {'percentOfTracks': 100}},
                       {'id': 53, 'title': 'Coming', 'releaseDate': '2999-01-01T00:00:00Z', 'monitored': False, 'statistics': {}}]
        self.folders = [{'id': 1, 'path': '/music/albums', 'defaultMonitorOption': 'all', 'defaultNewItemMonitorOption': 'none'}]
        self.profiles = [{'id': 1, 'name': 'Standard',
                          'primaryAlbumTypes': [{'albumType': {'id': i, 'name': n}, 'allowed': n == 'Album'}
                                                for i, n in enumerate(('Album', 'EP', 'Single', 'Broadcast'))],
                          'secondaryAlbumTypes': [{'albumType': {'id': i, 'name': n}, 'allowed': n == 'Studio'}
                                                  for i, n in enumerate(('Studio', 'Soundtrack', 'Live'))],
                          'releaseStatuses': []}]
        self.refresh, self.log = refresh, []

    def request(self, method, url, headers, timeout, json=None, params=None):
        path = url.split('/api/v1/')[1]
        self.log.append((method, path, copy.deepcopy(json)))
        assert headers['X-Api-Key'] == 'key'
        if (method, path) == ('GET', 'artist'):
            data = self.artists
        elif (method, path) == ('POST', 'artist'):
            data = dict(json, id=5)
            self.artists.append(data)
        elif path == 'rootfolder':
            data = copy.deepcopy(self.folders)
        elif path.startswith('rootfolder/'):
            self.folders[0].update(json)
            data = {}
        elif path == 'artist/editor':
            for a in self.artists:
                if a['id'] in json['artistIds']:
                    a.update(monitored=json['monitored'], monitorNewItems=json['monitorNewItems'])
            data = {}
        elif path.startswith('artist/'):
            if method == 'PUT':
                self.artists[0].update(json)
            data = copy.deepcopy(self.artists[0])
        elif path == 'metadataprofile':
            if method == 'POST':
                self.profiles.append(dict(json, id=9))
            data = self.profiles[-1] if method == 'POST' else self.profiles
        elif path == 'album/monitor':
            for a in self.albums:
                if a['id'] in json['albumIds']:
                    a['monitored'] = json['monitored']
            data = {}
        elif path == 'album':
            data = copy.deepcopy(self.albums)
        elif path.startswith('command/'):
            data = {'status': self.refresh}
        elif path == 'search':
            data = [{'album': {'title': 'x'}, 'artist': {'foreignArtistId': ARTIST}},
                    {'artist': {'artistName': '空谷 宙', 'foreignArtistId': ARTIST}}]
        else:
            data = {'id': 77}
        return SimpleNamespace(raise_for_status=lambda: None, content=b'x', json=lambda: data)

    def searched(self):
        return [j['albumIds'] for m, p, j in self.log if p == 'command' and j and j['name'] == 'AlbumSearch']


def client(fake):
    return lidarr_artists.LidarrArtists('http://lidarr/', 'key', session=fake, sleep=lambda s: None)


def test_a_pinned_artist_gets_everything_searched_that_is_missing():
    fake = FakeLidarr()
    assert client(fake).want_everything({'id': 5}, '/music/albums') == (5, 2)
    assert all(a['monitored'] for a in fake.albums)
    assert fake.searched() == [[50, 51]]                       # neither the complete one nor the announced one
    artist = fake.artists[0]
    assert artist['monitored'] and artist['monitorNewItems'] == 'all' and artist['metadataProfileId'] == 9
    profile = fake.profiles[-1]
    assert profile['name'] == lidarr_artists.PROFILE
    allowed = lambda kind: {t['albumType']['name'] for t in profile[kind] if t['allowed']}
    assert allowed('primaryAlbumTypes') == {'Album', 'EP', 'Single'}
    assert allowed('secondaryAlbumTypes') == {'Studio', 'Soundtrack'}
    # While the releases are read in, the artist wants nothing.
    puts = [j for m, p, j in fake.log if (m, p) == ('PUT', 'artist/5')]
    assert [p['monitored'] for p in puts] == [False, True] and puts[0]['monitorNewItems'] == 'none'


def test_a_new_artist_is_added_unmonitored_first():
    fake = FakeLidarr(artists=[])
    client(fake).want_everything({'foreignArtistId': ARTIST, 'artistName': '空谷 宙'}, '/music/albums')
    added = next(j for m, p, j in fake.log if (m, p) == ('POST', 'artist'))
    assert added['monitored'] is False and added['addOptions'] == {'monitor': 'none', 'searchForMissingAlbums': False}


def test_an_artist_with_thousands_of_releases_is_not_for_lidarr(monkeypatch):
    monkeypatch.setattr(lidarr_artists, 'MAX_RELEASES', 3)
    fake = FakeLidarr()
    assert client(fake).want_everything({'id': 5}, '/music/albums') == (None, 0)
    assert fake.artists[0]['monitored'] is False and fake.searched() == []


def test_when_lidarr_cannot_read_the_releases_nothing_is_monitored():
    fake = FakeLidarr(refresh='failed')
    with pytest.raises(lidarr_artists.Unavailable):
        client(fake).want_everything({'id': 5}, '/music/albums')
    assert fake.artists[0]['monitored'] is False and fake.searched() == []


def test_only_pinned_artists_stay_monitored():
    artist = lambda i, on: {'id': i, 'artistName': f'a{i}', 'monitored': on, 'monitorNewItems': 'all' if on else 'none'}
    fake = FakeLidarr(artists=[artist(1, True), artist(2, True), artist(3, False), artist(4, False)])
    assert client(fake).keep_only({2, 3}) == 1
    assert {a['id']: a['monitored'] for a in fake.artists} == {1: False, 2: True, 3: True, 4: False}
    assert fake.folders[0]['defaultMonitorOption'] == 'none'
    fake.log.clear()
    assert client(fake).keep_only({2, 3}) == 0
    assert not any(m == 'PUT' for m, _p, _j in fake.log)


def test_lidarrs_artist_is_found_by_its_files_or_by_musicbrainz_id(monkeypatch):
    asked = []
    monkeypatch.setattr(lidarr_artists, 'musicbrainz_artist', lambda name, titles: asked.append(name) or ARTIST)
    monkeypatch.setattr(lidarr_artists, 'musicbrainz_by_deezer', lambda deezer_id: ARTIST if deezer_id == 7 else None)
    fake = FakeLidarr()
    assert client(fake).find('Sora Vale', ['Quiet Harbor'])['id'] == 5 and asked == ['Sora Vale']
    fake.artists = []
    assert client(fake).find('Sora Vale', ['Quiet Harbor'])['foreignArtistId'] == ARTIST
    assert client(fake).find('Renamed Since', [], 7)['foreignArtistId'] == ARTIST and len(asked) == 2
    fake.artists = [{'id': 8, 'artistName': 'sora  vale', 'foreignArtistId': 'z', 'statistics': {'trackFileCount': 3}}]
    asked.clear()
    assert client(fake).find('Sora Vale', [])['id'] == 8 and asked == []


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


def test_one_lidarr_serves_every_user():
    from lidarr_catalog import lidarr_for_user
    one = [('http://lidarr', 'key')]
    assert lidarr_for_user(0, one) == lidarr_for_user(3, one) == one[0]
    two = [('http://a', 'ka'), ('http://b', 'kb')]
    assert lidarr_for_user(1, two) == two[1] and lidarr_for_user(3, two) == two[0]
    assert lidarr_for_user(0, []) is None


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
