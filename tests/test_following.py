"""following: recent releases of the artist the listener means, nothing older."""
import copy
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import following

TODAY = datetime(2026, 12, 18, tzinfo=timezone.utc)
ARTIST, NAMESAKE = 'id-composer', 'id-namesake'


def answer(data, status=200):
    return SimpleNamespace(status_code=status, json=lambda: data)


class MusicBrainz:
    """Two artists answer to "Sora Vale": a composer listed under another main
    name, and a band of exactly that name."""

    def __init__(self, recordings, busy=0):
        self.recordings, self.busy, self.queries = recordings, busy, []

    def __call__(self, url, params, headers, timeout):
        if self.busy:
            self.busy -= 1
            return answer({}, 503)
        self.queries.append(params['query'])
        assert 'http' in headers['User-Agent']
        if url.endswith('artist/'):
            return answer({'artists': [{'id': NAMESAKE, 'name': 'Sora Vale'},
                                       {'id': ARTIST, 'name': '空谷 宙', 'aliases': [{'name': 'Sora Vale'}]},
                                       {'id': 'other', 'name': 'Sora Vale Tribute'}]})
        return answer({'recordings': [{'title': t, 'artist-credit': [{'artist': {'id': i}}]} for t, i in self.recordings]})


def test_an_artist_is_recognised_by_the_songs_not_by_the_name():
    mb = MusicBrainz([('Quiet Harbor (opening)', ARTIST), ('Other', NAMESAKE)])
    found = following.musicbrainz_artist('Sora Vale', ['Quiet Harbor [TV size]'], get=mb, sleep=lambda s: None)
    assert found == ARTIST
    assert 'other' not in mb.queries[1]                      # "Sora Vale Tribute" is someone else


def test_an_artist_with_no_song_in_common_is_nobody():
    mb = MusicBrainz([('Other', NAMESAKE)])
    assert following.musicbrainz_artist('Sora Vale', ['Quiet Harbor'], get=mb, sleep=lambda s: None) is None
    assert following.musicbrainz_artist('Sora Vale', [], get=mb, sleep=lambda s: None) is None


def test_an_artist_is_found_by_the_deezer_page_musicbrainz_links_to():
    asked = []

    def pages(*artists, status=200):
        def get(url, params, headers, timeout):
            asked.append((url, params['resource']))
            return answer({'relations': [{'artist': {'id': a}} for a in artists]}, status)
        return get
    by_link = lambda get, deezer_id=7: following.musicbrainz_by_deezer(deezer_id, get=get, sleep=lambda s: None)
    assert by_link(pages(ARTIST)) == ARTIST
    assert asked == [('https://musicbrainz.org/ws/2/url', 'https://www.deezer.com/artist/7')]
    assert by_link(pages(status=404)) is None and len(asked) == 2            # no such page: not asked again
    assert by_link(pages(ARTIST, NAMESAKE)) is None                          # a page two artists share says nothing
    assert by_link(pages(ARTIST), None) is None and len(asked) == 3


def test_a_busy_musicbrainz_is_asked_again_and_silence_is_not_an_answer():
    waits = []
    mb = MusicBrainz([('Quiet Harbor', ARTIST)], busy=2)
    assert following.musicbrainz_artist('Sora Vale', ['Quiet Harbor'], get=mb, sleep=waits.append) == ARTIST
    assert len(waits) == 4 and waits[2] > waits[0] >= 1      # never more than one request a second
    with pytest.raises(following.Unavailable):
        following.musicbrainz_artist('Sora Vale', ['x'], get=MusicBrainz([], busy=99), sleep=lambda s: None)


def deezer(**paths):
    def get(url, params=None, timeout=None):
        path = url.split('api.deezer.com')[1]
        return answer(paths['search'] if path == '/search' else paths['routes'].get(path, {'data': []}))
    return get


def test_deezers_artist_is_the_one_with_the_listeners_song():
    get = deezer(search={'data': [{'title': 'Quiet Harbor', 'artist': {'id': 1, 'name': 'Cover Band'}},
                                  {'title': 'Quiet Harbor (Live)', 'artist': {'id': 7, 'name': 'SORA VALE'}}]}, routes={})
    assert following.deezer_artist('Sora Vale', ['Quiet Harbor'], get=get) == 7
    assert following.deezer_artist('Sora Vale', ['Unknown Song'], get=get) is None


def test_deezers_artist_is_also_known_by_their_releases():
    found = {'data': [{'id': 1, 'name': 'Sora Vale'}, {'id': 2, 'name': 'sora vale'}, {'id': 3, 'name': 'Sora Vale Band'}]}
    get = deezer(search={'data': []}, routes={'/search/artist': found,
                                              '/artist/1/albums': {'data': [{'title': 'Someone Else'}]},
                                              '/artist/2/albums': {'data': [{'title': 'Paper Boats (feat. Ilo)'}]},
                                              '/artist/3/albums': {'data': [{'title': 'Paper Boats'}]}})
    many = [f'Only here {n}' for n in range(20)]
    assert following.deezer_artist('Sora Vale', many + ['Paper Boats'], get=get) == 2
    assert following.deezer_artist('Sora Vale', many, get=get) is None       # a namesake, as far as anyone knows


RELEASES = {
    '/artist/7/albums': {'data': [
        {'id': 1, 'title': 'Old Album', 'release_date': '2021-01-01', 'record_type': 'album'},
        {'id': 2, 'title': 'New Single', 'release_date': '2026-12-10', 'record_type': 'single'},
        {'id': 3, 'title': 'New Album', 'release_date': '2026-11-20', 'record_type': 'album'},
        {'id': 4, 'title': 'Anniversary', 'release_date': '2026-12-12', 'record_type': 'album'},
        {'id': 5, 'title': 'Hits', 'release_date': '2026-12-01', 'record_type': 'compile'},
        {'id': 6, 'title': 'Coming', 'release_date': '2027-01-09', 'record_type': 'single'}]},
    '/album/2/tracks': {'data': [{'id': 20, 'title': 'Single', 'rank': 5, 'artist': {'name': 'Host Act'}}, {'id': 21, 'title': 'Single (Sped Up)', 'rank': 9}]},
    '/album/3/tracks': {'data': [{'id': 30, 'title': 'Quiet one', 'rank': 1}, {'id': 31, 'title': 'The hit', 'rank': 99},
                                 {'id': 32, 'title': 'Single', 'rank': 50}]},
    '/album/4/tracks': {'data': [{'id': 40, 'title': 'From 1996', 'rank': 99}]},
    '/track/20': {'isrc': 'USAAA2600001'}, '/track/30': {'isrc': 'USAAA2500001'}, '/track/31': {'isrc': ''},
    '/track/40': {'isrc': 'USAAA9600001'},
}


def test_only_recent_new_songs_newest_release_first_the_popular_ones_first():
    get = deezer(search={}, routes=RELEASES)
    titles = lambda **kw: [s['title'] for s in following.recent_songs(7, 'Sora Vale', 60, get=get, today=TODAY, **kw)]
    # No old album, compilation, announced release, sped-up version, or 1996 song on a new edition.
    assert titles() == ['Single', 'The hit', 'Quiet one']
    assert titles(limit=2) == ['Single', 'The hit']
    # The song they only feature on is its own artist's.
    artists = [s['artist'] for s in following.recent_songs(7, 'Sora Vale', 60, get=get, today=TODAY)]
    assert artists == ['Host Act', 'Sora Vale', 'Sora Vale']
    assert titles(owned=lambda artist, title: title == 'Single') == ['The hit', 'Quiet one']


class FakeLidarr:
    """Lidarr's API: one artist with an old album wanted and a recent single."""

    def __init__(self, artists=None, refresh='completed'):
        self.artists = artists if artists is not None else [
            {'id': 5, 'artistName': '空谷 宙', 'foreignArtistId': ARTIST, 'monitored': True, 'monitorNewItems': 'all',
             'metadataProfileId': 1, 'rootFolderPath': '/music/albums', 'path': '/music/albums/Sora Vale',
             'statistics': {'trackFileCount': 0}}]
        self.albums = [{'id': 50, 'title': 'Old', 'releaseDate': '2004-01-01T00:00:00Z', 'monitored': True, 'statistics': {}},
                       {'id': 51, 'title': 'Fresh', 'releaseDate': '2026-12-01T00:00:00Z', 'monitored': False, 'statistics': {}}]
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
    return following.Lidarr('http://lidarr/', 'key', session=fake, sleep=lambda s: None)


def test_following_wants_recent_releases_and_nothing_older():
    fake = FakeLidarr()
    assert client(fake).follow({'id': 5}, '/music/albums', 60, TODAY) == (ARTIST, 5)
    assert {a['title']: a['monitored'] for a in fake.albums} == {'Old': False, 'Fresh': True}
    assert fake.searched() == [[51]]
    artist = fake.artists[0]
    assert artist['monitored'] and artist['monitorNewItems'] == 'new' and artist['metadataProfileId'] == 9
    profile = fake.profiles[-1]
    assert profile['name'] == following.FOLLOWED_PROFILE
    allowed = lambda kind: {t['albumType']['name'] for t in profile[kind] if t['allowed']}
    assert allowed('primaryAlbumTypes') == {'Album', 'EP', 'Single'}
    assert allowed('secondaryAlbumTypes') == {'Studio', 'Soundtrack'}
    # While the singles are read in, the artist wants nothing.
    puts = [j for m, p, j in fake.log if (m, p) == ('PUT', 'artist/5')]
    assert [p['monitored'] for p in puts] == [False, True] and puts[0]['monitorNewItems'] == 'none'


def test_following_again_only_looks_at_what_is_recent_now():
    fake = FakeLidarr()
    client(fake).follow({'id': 5}, '/music/albums', 60, TODAY)
    fake.log.clear()
    client(fake).follow({'id': 5}, '/music/albums', 60, datetime(2027, 3, 1, tzinfo=timezone.utc))
    assert not any(m == 'PUT' and p == 'artist/5' for m, p, _ in fake.log)
    assert not any(a['monitored'] for a in fake.albums) and fake.searched() == []


def test_a_new_artist_is_added_without_its_back_catalogue():
    fake = FakeLidarr(artists=[])
    client(fake).follow({'foreignArtistId': ARTIST, 'artistName': '空谷 宙'}, '/music/albums', 60, TODAY)
    added = next(j for m, p, j in fake.log if (m, p) == ('POST', 'artist'))
    assert added['monitored'] is False and added['addOptions'] == {'monitor': 'none', 'searchForMissingAlbums': False}
    assert fake.searched() == [[51]]


def test_when_lidarr_cannot_read_the_releases_the_artist_stays_unfollowed():
    fake = FakeLidarr(refresh='failed')
    with pytest.raises(following.Unavailable):
        client(fake).follow({'id': 5}, '/music/albums', 60, TODAY)
    assert fake.artists[0]['monitored'] is False and fake.searched() == []


def test_lidarrs_artist_is_found_by_its_files_or_by_musicbrainz_id(monkeypatch):
    asked = []
    monkeypatch.setattr(following, 'musicbrainz_artist', lambda name, titles: asked.append(name) or ARTIST)
    monkeypatch.setattr(following, 'musicbrainz_by_deezer', lambda deezer_id: ARTIST if deezer_id == 7 else None)
    fake = FakeLidarr()
    assert client(fake).find('Sora Vale', ['Quiet Harbor'])['id'] == 5 and asked == ['Sora Vale']
    fake.artists = []
    assert client(fake).find('Sora Vale', ['Quiet Harbor'])['foreignArtistId'] == ARTIST
    assert client(fake).find('Renamed Since', [], 7)['foreignArtistId'] == ARTIST and len(asked) == 2
    fake.artists = [{'id': 8, 'artistName': 'sora  vale', 'foreignArtistId': 'z', 'statistics': {'trackFileCount': 3}}]
    asked.clear()
    assert client(fake).find('Sora Vale', [])['id'] == 8 and asked == []
