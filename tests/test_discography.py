"""discography: the artist the listener means, an album's songs, an artist's catalogue."""
from types import SimpleNamespace

import pytest

import discography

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
    found = discography.musicbrainz_artist('Sora Vale', ['Quiet Harbor [TV size]'], get=mb, sleep=lambda s: None)
    assert found == ARTIST
    assert 'other' not in mb.queries[1]                      # "Sora Vale Tribute" is someone else


def test_an_artist_with_no_song_in_common_is_nobody():
    mb = MusicBrainz([('Other', NAMESAKE)])
    assert discography.musicbrainz_artist('Sora Vale', ['Quiet Harbor'], get=mb, sleep=lambda s: None) is None
    assert discography.musicbrainz_artist('Sora Vale', [], get=mb, sleep=lambda s: None) is None


def test_an_artist_is_found_by_the_deezer_page_musicbrainz_links_to():
    asked = []

    def pages(*artists, status=200):
        def get(url, params, headers, timeout):
            asked.append((url, params['resource']))
            return answer({'relations': [{'artist': {'id': a}} for a in artists]}, status)
        return get
    by_link = lambda get, deezer_id=7: discography.musicbrainz_by_deezer(deezer_id, get=get, sleep=lambda s: None)
    assert by_link(pages(ARTIST)) == ARTIST
    assert asked == [('https://musicbrainz.org/ws/2/url', 'https://www.deezer.com/artist/7')]
    assert by_link(pages(status=404)) is None and len(asked) == 2            # no such page: not asked again
    assert by_link(pages(ARTIST, NAMESAKE)) is None                          # a page two artists share says nothing
    assert by_link(pages(ARTIST), None) is None and len(asked) == 3


def test_a_busy_musicbrainz_is_asked_again_and_silence_is_not_an_answer():
    waits = []
    mb = MusicBrainz([('Quiet Harbor', ARTIST)], busy=2)
    assert discography.musicbrainz_artist('Sora Vale', ['Quiet Harbor'], get=mb, sleep=waits.append) == ARTIST
    assert len(waits) == 4 and waits[2] > waits[0] >= 1      # never more than one request a second
    with pytest.raises(discography.Unavailable):
        discography.musicbrainz_artist('Sora Vale', ['x'], get=MusicBrainz([], busy=99), sleep=lambda s: None)


def deezer(**paths):
    def get(url, params=None, timeout=None):
        path = url.split('api.deezer.com')[1]
        return answer(paths['search'] if path == '/search' else paths['routes'].get(path, {'data': []}))
    return get


def test_deezers_artist_is_the_one_with_the_listeners_song():
    get = deezer(search={'data': [{'title': 'Quiet Harbor', 'artist': {'id': 1, 'name': 'Cover Band'}},
                                  {'title': 'Quiet Harbor (Live)', 'artist': {'id': 7, 'name': 'SORA VALE'}}]}, routes={})
    assert discography.deezer_artist('Sora Vale', ['Quiet Harbor'], get=get) == 7
    assert discography.deezer_artist('Sora Vale', ['Unknown Song'], get=get) is None


def test_deezers_artist_is_also_known_by_their_releases():
    found = {'data': [{'id': 1, 'name': 'Sora Vale'}, {'id': 2, 'name': 'sora vale'}, {'id': 3, 'name': 'Sora Vale Band'}]}
    get = deezer(search={'data': []}, routes={'/search/artist': found,
                                              '/artist/1/albums': {'data': [{'title': 'Someone Else'}]},
                                              '/artist/2/albums': {'data': [{'title': 'Paper Boats (feat. Ilo)'}]},
                                              '/artist/3/albums': {'data': [{'title': 'Paper Boats'}]}})
    many = [f'Only here {n}' for n in range(20)]
    assert discography.deezer_artist('Sora Vale', many + ['Paper Boats'], get=get) == 2
    assert discography.deezer_artist('Sora Vale', many, get=get) is None       # a namesake, as far as anyone knows


RELEASES = {
    '/artist/7/albums': {'data': [
        {'id': 2, 'title': 'Low Tide', 'record_type': 'single', 'fans': 900},
        {'id': 3, 'title': 'Quiet Harbor (Deluxe Edition)', 'record_type': 'album', 'fans': 500},
        {'id': 1, 'title': 'Quiet Harbor', 'record_type': 'album', 'fans': 100},
        {'id': 4, 'title': 'Live at the Pier', 'record_type': 'album', 'fans': 800},
        {'id': 5, 'title': 'Best Of', 'record_type': 'compile', 'fans': 999}]},
    '/album/1/tracks': {'data': [{'id': 10, 'title': 'Low Tide'}, {'id': 11, 'title': 'Live Forever', 'artist': {'name': 'Host Act'}}]},
    '/album/2/tracks': {'data': [{'id': 20, 'title': 'Low Tide'}, {'id': 21, 'title': 'Low Tide (Sped Up)'}, {'id': 22, 'title': 'B-Side'}]},
    '/album/3/tracks': {'data': [{'id': 30, 'title': 'Low Tide'}, {'id': 31, 'title': 'Hidden Song'}]},
}


def test_a_catalogue_has_every_song_once_under_its_plainest_album():
    songs = discography.catalogue(7, 'Sora Vale', get=deezer(search={}, routes=RELEASES), sleep=lambda s: None)
    assert [(s['title'], s['album'], s['deezer_track']) for s in songs] == [
        ('Low Tide', 'Quiet Harbor', 10), ('Live Forever', 'Quiet Harbor', 11),
        ('Hidden Song', 'Quiet Harbor (Deluxe Edition)', 31), ('B-Side', 'Low Tide', 22)]
    assert [s['artist'] for s in songs] == ['Sora Vale', 'Host Act', 'Sora Vale', 'Sora Vale']
    assert len(discography.catalogue(7, 'Sora Vale', 2, get=deezer(search={}, routes=RELEASES), sleep=lambda s: None)) == 2


@pytest.mark.parametrize('title, other', [('Harbor (Live)', True), ('Harbor - Sped Up', True), ('Live at the Pier', True),
                                          ('Harbor [Karaoke Version]', True), ('Live Forever', False), ('Remix', False),
                                          ('Harbor (feat. Ilo Marsh)', False), ('', False)])
def test_a_version_is_told_from_a_word_in_the_title(title, other):
    assert discography.is_other_version(title) is other


def _album_search(monkeypatch, tracks, title='Quiet Harbor'):
    release = {'id': 1, 'title': title, 'record_type': 'album', 'artist': {'id': 7, 'name': 'Sora Vale'}}

    def get(url, params=None, timeout=None):
        data = tracks if url.endswith('/tracks') else [release]
        return SimpleNamespace(json=lambda: {'data': data})
    monkeypatch.setattr(discography.requests, 'get', get)


def test_a_chosen_album_is_known_by_one_song_when_its_title_is_exact(monkeypatch):
    tracks = [{'id': 1, 'title': 'Low Tide'}, {'id': 2, 'title': 'Lantern'}, {'id': 3, 'title': 'Snow'}]
    _album_search(monkeypatch, tracks)
    assert discography.album_tracks('Sora Vale', 'Quiet Harbor', ['Low Tide']) == []
    found = discography.album_tracks('Sora Vale', 'Quiet Harbor', ['Low Tide'], named=True)
    assert [t['deezer_track'] for t in found] == [1, 2, 3]
    assert discography.album_tracks('Sora Vale', 'Quiet Harbor', ['Another Song'], named=True) == []
    _album_search(monkeypatch, tracks, title='Quiet Harbor (Deluxe Edition)')
    assert discography.album_tracks('Sora Vale', 'Quiet Harbor', ['Low Tide'], named=True) == []
