"""similar_sources: songs like a loved song from YouTube Music and Deezer,
and Last.fm left alone once it refuses the key."""
from types import SimpleNamespace

import pytest

import similar_sources

# conftest keeps every test offline by replacing these three; these tests call
# the real ones with stand-ins for the services.
SONG_RADIO = similar_sources.SimilarSongs.song_radio
ARTIST_RADIO = similar_sources.SimilarSongs.artist_radio
RELATED = similar_sources.SimilarSongs.related_artists


class FakeYT:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, 0

    def search(self, query, filter, limit):
        self.calls += 1
        if self.fail:
            raise ConnectionError('no route')
        return [{'videoId': 'cover', 'artists': [{'name': 'Cover Band'}]},
                {'videoId': 'seed', 'artists': [{'name': 'Velmor Ridge'}]}]

    def get_watch_playlist(self, videoId, radio, limit):
        assert videoId == 'seed' and radio
        tracks = [{'videoId': 'seed', 'title': 'Hepf Ceus Salsw', 'artists': [{'name': 'Velmor Ridge'}]}]
        tracks += [{'videoId': f'v{i}', 'title': f'Song {i}', 'artists': [{'name': f'Band {i}'}],
                    'album': {'name': 'An Album'}} for i in range(40)]
        return {'tracks': tracks}


def test_the_song_radio_starts_from_the_artists_own_song_and_leaves_it_out():
    finder = similar_sources.SimilarSongs(ytmusic_factory=FakeYT)
    songs = SONG_RADIO(finder, 'Velmor Ridge', 'Hepf Ceus Salsw', limit=5)
    assert [s['artist'] for s in songs] == [f'Band {i}' for i in range(5)]
    assert all(s['source'] == 'ytmusic_radio' and s['album'] == 'An Album' for s in songs)


def test_a_radio_can_be_asked_for_only_when_the_artists_own_song_is_found():
    finder = similar_sources.SimilarSongs(ytmusic_factory=FakeYT)
    assert SONG_RADIO(finder, 'Velmor Ridge', 'Hepf Ceus Salsw', limit=5, sure=True)
    assert SONG_RADIO(finder, 'Somebody Else', 'Hepf Ceus Salsw', sure=True) == []


def test_a_service_that_keeps_failing_is_left_alone_for_the_cycle():
    yt = FakeYT(fail=True)
    finder = similar_sources.SimilarSongs(ytmusic_factory=lambda: yt)
    for _ in range(6):
        assert SONG_RADIO(finder, 'A', 'b') == []
    assert yt.calls == similar_sources.FAILURES_BEFORE_PAUSE and finder.youtube.paused


def deezer(responses, calls):
    def get(url, params=None, timeout=None):
        calls.append(url)
        for path, data in responses.items():
            if url.endswith(path):
                return SimpleNamespace(json=lambda data=data: data)
        return SimpleNamespace(json=lambda: {'error': {'code': 800, 'message': 'no data'}})
    return get


def test_the_artist_radio_leaves_out_the_artists_own_songs_and_counts_for_less():
    calls = []
    finder = similar_sources.SimilarSongs(get=deezer({
        '/search/artist': {'data': [{'id': 9, 'name': 'Velmor Ridge Tribute'}, {'id': 7, 'name': 'Velmor Ridge'}]},
        '/artist/7/radio': {'data': [{'title': 'Ynuab of Jecf', 'artist': {'name': 'Velmor Ridge'}},
                                     {'title': 'Steady Now', 'artist': {'name': 'Harbor Lights'}, 'album': {'title': 'Harbor Lights'}}]},
    }, calls))
    songs = ARTIST_RADIO(finder, 'Velmor Ridge')
    assert songs == [{'artist': 'Harbor Lights', 'title': 'Steady Now', 'album': 'Harbor Lights', 'source': 'deezer_artist_radio',
                      'weight': similar_sources.DEEZER_RADIO_WEIGHT}]
    ARTIST_RADIO(finder, 'Velmor Ridge')
    assert len(calls) == 2                   # the artist and its radio are asked once a cycle


def test_related_artists_come_from_deezer_and_are_kept_for_the_cycle():
    calls = []
    finder = similar_sources.SimilarSongs(get=deezer({
        '/search/artist': {'data': [{'id': 7, 'name': 'Velmor Ridge'}]},
        '/artist/7/related': {'data': [{'name': 'Cold Coast'}, {'name': 'River Nine'}]},
    }, calls))
    assert RELATED(finder, 'Velmor Ridge') == ['Cold Coast', 'River Nine'] == RELATED(finder, 'velmor ridge')
    assert len(calls) == 2


def test_an_artist_deezer_does_not_know_by_that_name_has_no_radio():
    finder = similar_sources.SimilarSongs(get=deezer({'/search/artist': {'data': [{'id': 1, 'name': 'Other'}]}}, []))
    assert ARTIST_RADIO(finder, 'Velmor Ridge') == [] and RELATED(finder, 'Velmor Ridge') == []


def test_every_source_is_asked_for_a_song():
    finder = similar_sources.SimilarSongs(lastfm=lambda a, t: [{'artist': 'L', 'title': 'x', 'confidence': 0.5}])
    finder.song_radio = lambda artist, title: [{'artist': 'Y', 'title': 'y', 'source': 'ytmusic_radio'}]
    finder.artist_radio = lambda artist: [{'artist': 'D', 'title': 'd', 'source': 'deezer_artist_radio'}]
    assert [r['source'] for r in finder('A', 'b')] == ['lastfm_similar', 'ytmusic_radio', 'deezer_artist_radio']


@pytest.mark.parametrize('text, refused', [
    ('Pro Required - The owner of this API key must have an active Pro subscription to call this method', True),
    ('Invalid API key - You must be granted a valid key by last.fm', True),
    ('Track not found', False),
])
def test_last_fm_refusing_the_key_is_told_apart_from_a_song_it_does_not_know(text, refused):
    assert similar_sources.lastfm_refused(RuntimeError(text))[0] is refused


def test_once_last_fm_refuses_the_key_it_is_not_asked_again(monkeypatch):
    import sys
    import app
    asked = []

    class Track:
        def get_similar(self, limit):
            asked.append(limit)
            raise RuntimeError('Pro Required - The owner of this API key must have an active Pro subscription')

    network = SimpleNamespace(get_track=lambda artist, title: Track())
    monkeypatch.setitem(sys.modules, 'pylast', SimpleNamespace(LastFMNetwork=lambda api_key: network))
    monkeypatch.setattr(app, 'LAST_FM_API_KEY', 'a-key')
    monkeypatch.setattr(app, '_LASTFM_REFUSED', '')
    analyzer = app.MusicAIAnalyzer.__new__(app.MusicAIAnalyzer)
    monkeypatch.setattr(analyzer, '_get_similar_tracks_from_deezer', lambda *a, **k: [], raising=False)
    analyzer.get_similar_tracks_from_lastfm('Velmor Ridge', 'Keep Going')
    analyzer.get_similar_tracks_from_lastfm('Cold Coast', 'Some Feeling')
    assert len(asked) == 1 and 'Pro' in app._LASTFM_REFUSED
    assert analyzer.similar_songs().lastfm('Harbor Lights', 'Far Away') == []


@pytest.mark.parametrize('title, artist, clean', [
    ('Niru Vane - Paper Crown (Official Video)', 'Niru Vane', 'Paper Crown'),
    ('Hollow [Official Music Video] [4K UPGRADE]', 'Ijwmuqy', 'Hollow'),
    ('Night Drive (Remastered Radio Edit)', 'Neon Avenue', 'Night Drive (Remastered Radio Edit)'),
    ('Song (feat. Someone)', 'X', 'Song (feat. Someone)'),
])
def test_a_music_videos_title_is_read_as_the_songs(title, artist, clean):
    assert similar_sources.clean_title(title, artist) == clean


def test_uploads_by_anyone_are_left_out_of_the_radio():
    class YT(FakeYT):
        def get_watch_playlist(self, videoId, radio, limit):
            return {'tracks': [{'videoId': 'a', 'title': 'Live at my house', 'artists': [{'name': 'Fan'}],
                                'videoType': 'MUSIC_VIDEO_TYPE_UGC'},
                               {'videoId': 'b', 'title': 'Steady Now (Official Video)', 'artists': [{'name': 'Harbor Lights'}],
                                'videoType': 'MUSIC_VIDEO_TYPE_OMV'}]}
    finder = similar_sources.SimilarSongs(ytmusic_factory=YT)
    assert [(s['artist'], s['title']) for s in SONG_RADIO(finder, 'Velmor Ridge', 'x')] == [('Harbor Lights', 'Steady Now')]
