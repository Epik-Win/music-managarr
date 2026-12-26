"""pins: what a listener pins in Plexamp is completed or downloaded, and kept."""
import asyncio
import json
import os
from types import SimpleNamespace as NS

import pytest

import pins

SERVER = 'abc123'
HOUR = 3600


def item(kind, key, title, parent='', guid='', server=SERVER, **more):
    return dict({'source': server, 'key': f'/library/metadata/{key}/children',
                 'ratingKey': str(key), 'type': kind, 'title': title, 'parentTitle': parent, 'guid': guid,
                 'addedAt': key, 'radio': False}, **more)


class Album:
    type = 'album'

    def __init__(self, key, artist, title, songs, guid=''):
        self.ratingKey, self.parentTitle, self.title, self.guid, self.songs = key, artist, title, guid, songs

    def tracks(self):
        return [NS(title=t) for t in self.songs]


class Artist:
    type = 'artist'

    def __init__(self, key, title, songs, guid=''):
        self.ratingKey, self.title, self.guid, self.songs = key, title, guid, songs

    def tracks(self):
        return [NS(title=t) for t in self.songs]


class Section:
    def __init__(self, *items):
        self.items, self._server = list(items), self

    def fetchItem(self, key):
        from plexapi.exceptions import NotFound
        for i in self.items:
            if i.ratingKey == key:
                return i
        raise NotFound('gone')

    def searchAlbums(self, title):
        return [i for i in self.items if i.type == 'album' and i.title == title]

    def searchArtists(self, title):
        return [i for i in self.items if i.type == 'artist' and i.title == title]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Ann owns the server; Ben let his pins be read; Cai didn't."""
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    lists = {'ann': [], 'ben': []}
    monkeypatch.setattr(pins, 'everyone', lambda: ['ann', 'ben', 'cai'])
    monkeypatch.setattr(pins, 'is_owner', lambda user: user == 'ann')
    monkeypatch.setattr(pins, 'may_read', lambda user: user == 'ben')
    monkeypatch.setattr(pins, 'access_of', lambda user: (user, user) if user in lists else None)
    monkeypatch.setattr(pins, 'read_list', lambda token, account, had_some=False: lists[account])
    monkeypatch.setattr(pins, 'album_tracks', lambda artist, title, present, named: [
        {'title': t, 'deezer_track': n} for n, t in enumerate(('Low Tide', 'Lantern', 'Snow'), 1)])
    monkeypatch.setattr(pins, 'deezer_artist', lambda name, titles: 7)
    monkeypatch.setattr(pins, 'catalogue', lambda artist_id, name, limit: [
        {'artist': name, 'title': t, 'album': 'Quiet Harbor', 'deezer_track': n}
        for n, t in enumerate(('Low Tide', 'Lantern', 'Snow'), 1)])
    return NS(lists=lists, folder=tmp_path)


LIBRARY = Section(Album(10, 'Sora Vale', 'Quiet Harbor', ['Low Tide'], 'plex://album/q'),
                  Artist(20, 'Ilo Marsh', ['Low Tide', 'Snow'], 'plex://artist/i'))


def test_only_albums_artists_and_playlists_of_this_server_count():
    found = pins.pinned_music([
        item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q'), item('artist', 20, 'Ilo Marsh', guid='plex://artist/i'),
        item('playlist', 30, 'Road Trip'), item('playlist', 31, 'Films', playlistType='video'), item('track', 32, 'Low Tide'), item('album', 40, 'Elsewhere', 'X', server='other'),
        item('artist', 50, 'A Station', radio=True), {'type': 'album'}, 'rubbish'], SERVER)
    longer = item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q', server=f'server://{SERVER}/com.plexapp.plugins.library')
    assert list(pins.pinned_music([longer], SERVER)) == ['plex://album/q']
    assert {k: (p['type'], p['artist'], p['album']) for k, p in found.items()} == {
        'plex://album/q': ('album', 'Sora Vale', 'Quiet Harbor'), 'plex://artist/i': ('artist', 'Ilo Marsh', ''),
        'playlist:30': ('playlist', '', '')}


def test_a_pinned_album_wants_the_songs_it_lacks(home):
    home.lists['ann'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    assert pins.sync(LIBRARY, SERVER, now=1000) == {'new': 1, 'gone': 0}
    user, pin_id, key, song = pins.next_song(now=1000)
    assert (user, song['title'], song['album'], song['deezer_track']) == ('ann', 'Lantern', 'Quiet Harbor', 2)
    pins.settled(user, pin_id, key, True)
    user, pin_id, key, song = pins.next_song(now=1000)
    assert song['title'] == 'Snow'
    for _ in range(pins.MAX_TRIES):
        pins.settled(user, pin_id, key, False)
    assert pins.next_song(now=1000) is None
    assert pins.summary('ann')[0] == {'type': 'album', 'name': 'Quiet Harbor — Sora Vale', 'looked': True, 'here': 1,
                                      'to_get': 0, 'got': 1, 'failed': 1, 'note': '', 'lidarr': False}


def test_a_song_deleted_after_its_download_stays_deleted(home):
    home.lists['ann'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    pins.sync(LIBRARY, SERVER, now=1000)
    while pins.next_song(now=1000):
        pins.settled(*pins.next_song(now=1000)[:3], True)
    pins.sync(LIBRARY, SERVER, now=1000 + 25 * HOUR)           # the library has only the first song again
    assert pins.next_song(now=1000 + 25 * HOUR) is None


def test_an_album_read_anew_by_plex_is_found_by_its_id_or_name(home):
    home.lists['ann'] = [item('album', 999, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    pins.sync(LIBRARY, SERVER, now=1000)
    assert pins.references('ann') == ({'10'}, set())
    home.lists['ben'] = [item('album', 998, 'Lost Album', 'Sora Vale', 'plex://album/l')]
    pins.sync(LIBRARY, SERVER, now=1000)
    assert pins.summary('ben')[0]['note'] == 'not in the library any more'


def test_lidarr_goes_first_with_a_pinned_artist_and_musicai_gets_the_rest(home):
    asked = []

    class Lidarr:
        url = 'http://lidarr'

        def find(self, name, titles, deezer_id):
            return {'id': 5}

        def want_everything(self, artist, root):
            asked.append((artist['id'], root))
            return 5, 3

        def keep_only(self, ids):
            asked.append(ids)
    lidarr = Lidarr()
    home.lists['ann'] = [item('artist', 20, 'Ilo Marsh', guid='plex://artist/i')]
    pins.sync(LIBRARY, SERVER, lambda user: lidarr, '/music/albums', now=1000)
    pins.keep_lidarr_to_pins(lambda user: lidarr, changed=True, now=1000)
    assert asked == [(5, '/music/albums'), {5}]
    assert pins.next_song(now=1000) is None and pins.summary('ann', now=1000)[0]['lidarr']
    later = 1000 + pins.LIDARR_HEAD_START_HOURS * HOUR
    complete = Section(Artist(20, 'Ilo Marsh', ['Low Tide', 'Lantern', 'Snow'], 'plex://artist/i'))
    pins.sync(complete, SERVER, lambda user: lidarr, now=later)     # Lidarr brought the missing one
    assert pins.next_song(now=later) is None and len(asked) == 2    # and is not asked again
    home.lists['ann'] = []
    assert pins.sync(complete, SERVER, now=later)['gone'] == 1
    pins.keep_lidarr_to_pins(lambda user: lidarr, changed=True, now=later)
    assert asked[-1] == set()


def test_without_lidarr_the_songs_are_wanted_at_once(home):
    home.lists['ann'] = [item('artist', 20, 'Ilo Marsh', guid='plex://artist/i')]
    pins.sync(LIBRARY, SERVER, now=1000)
    assert pins.next_song(now=1000)[3]['title'] == 'Lantern'


def test_albums_come_before_a_long_catalogue(home):
    home.lists['ann'] = [item('artist', 20, 'Ilo Marsh', guid='plex://artist/i')]
    home.lists['ben'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    pins.sync(LIBRARY, SERVER, now=1000)
    assert pins.next_song(now=1000)[0] == 'ben'


def test_a_list_that_cannot_be_read_changes_nothing(home, monkeypatch):
    home.lists['ann'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    pins.sync(LIBRARY, SERVER, now=1000)
    home.lists['ann'] = None
    assert pins.sync(LIBRARY, SERVER, now=2000) == {'new': 0, 'gone': 0}
    assert pins.references() == ({'10'}, set()) and pins.load()['ann']['readable'] is False
    monkeypatch.setattr(pins, 'access_of', lambda user: 1 / 0)
    pins.sync(LIBRARY, SERVER, now=3000)
    assert pins.references() == ({'10'}, set())


def test_no_such_setting_means_no_pins_only_for_who_never_had_any(monkeypatch, tmp_path):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    answer = NS(status_code=404, json=lambda: {'errors': [{'code': 1002}]})
    asked = []
    monkeypatch.setattr(pins.requests, 'get', lambda url, **kw: asked.append(kw['params']) or answer)
    assert pins.read_list('t', 'u') == [] and pins.read_list('t', 'u', had_some=True) is None
    assert asked[0] == {'uuid': 'u', 'key': 'Pins'}
    answer.json = lambda: {'status': 404}
    assert pins.read_list('t', 'u') is None


def test_the_review_keeps_what_is_pinned(home):
    home.lists['ben'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    pins.sync(LIBRARY, SERVER, now=1000)
    keeps = pins.kept_by()
    assert keeps(NS(parentRatingKey=10, grandparentRatingKey=1)) and not keeps(NS(parentRatingKey=11, grandparentRatingKey=1))


def test_a_pin_is_a_choice_of_that_listener(home):
    import taste
    home.lists['ann'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    pins.sync(LIBRARY, SERVER, now=1000)
    assert pins.references('ANN') == ({'10'}, set()) and pins.references('ben') == (set(), set())
    song = taste.Song(key='1', artist='A', title='T', plays=1)
    plain = taste.liking(1, song)
    song.album_rating = taste.PINNED_RATING
    assert taste.liking(1, song) > plain


# -- a listener's leave ------------------------------------------------------------

@pytest.fixture
def plex(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    state = NS(token=None, username='ben', given_back=[])

    def get(url, params=None, headers=None, timeout=None):
        if url.endswith('/user'):
            return NS(status_code=200, raise_for_status=lambda: None,
                      json=lambda: {'username': state.username, 'email': 'x@example.com', 'uuid': 'u-1'})
        return NS(status_code=200, raise_for_status=lambda: None, json=lambda: {'authToken': state.token})
    monkeypatch.setattr(pins.requests, 'get', get)
    monkeypatch.setattr(pins.requests, 'post', lambda url, **kw: NS(raise_for_status=lambda: None, json=lambda: {'id': 5, 'code': 'xyz'}))
    state.confirms = True

    def delete(url, headers=None, timeout=None):
        if not state.confirms:
            raise pins.requests.ConnectionError('no answer')
        state.given_back.append(headers['X-Plex-Token'])
        return NS(status_code=204, raise_for_status=lambda: None)
    monkeypatch.setattr(pins.requests, 'delete', delete)
    return state


def test_a_listener_allows_it_and_takes_it_back(plex, tmp_path):
    sign_in = pins.start_sign_in()
    assert sign_in['address'].startswith('https://app.plex.tv/auth#?') and 'code=xyz' in sign_in['address']
    assert pins.finish_sign_in(sign_in, 'ben') == 'waiting' and not pins.may_read('ben')
    plex.token = 'bens-token'
    assert pins.finish_sign_in(sign_in, 'Ben') == 'allowed' and pins.may_read('Ben')
    assert os.stat(tmp_path / 'pins_access.json').st_mode & 0o077 == 0
    assert pins.forget('Ben') and plex.given_back == ['bens-token'] and not pins.may_read('Ben')


def test_somebody_elses_account_is_not_kept(plex, tmp_path):
    plex.token, plex.username = 'cais-token', 'cai'
    assert pins.finish_sign_in(pins.start_sign_in(), 'ben') == 'other'
    assert plex.given_back == ['cais-token'] and 'cais-token' not in (tmp_path / 'pins_access.json').read_text()


def test_access_plex_did_not_take_back_is_tried_again_and_never_used(plex, tmp_path):
    plex.token = 'bens-token'
    pins.finish_sign_in(pins.start_sign_in(), 'ben')
    plex.confirms = False
    assert pins.forget('ben') is False and not pins.may_read('ben') and pins.access_of('ben') is None
    plex.confirms = True
    assert pins.give_back() is True and plex.given_back == ['bens-token']
    assert 'bens-token' not in (tmp_path / 'pins_access.json').read_text()


def test_somebody_elses_access_plex_did_not_take_back_is_said_so(plex):
    plex.token, plex.username, plex.confirms = 'cais-token', 'cai', False
    assert pins.finish_sign_in(pins.start_sign_in(), 'ben') == 'other, not given back'


def test_access_withdrawn_during_another_sign_out_is_not_lost(plex, monkeypatch):
    with pins._editing('pins_access.json') as data:
        data.update({'_returned': ['first'], 'ben': {'token': 'bens-token', 'uuid': 'u-1'}})
    sign_out = pins.requests.delete

    def delete(url, headers=None, timeout=None):
        with pins._editing('pins_access.json') as data:            # ben presses "stop" at this moment
            if data.pop('ben', None):
                data['_returned'].append('bens-token')
        return sign_out(url, headers=headers, timeout=timeout)
    monkeypatch.setattr(pins.requests, 'delete', delete)
    assert pins.give_back() is False
    assert pins.give_back() is True and plex.given_back == ['first', 'bens-token']


def test_the_owner_keeps_their_pins_when_the_mapping_vanishes_midway(home, monkeypatch):
    home.lists['ann'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    pins.sync(LIBRARY, SERVER, now=1000)
    monkeypatch.setattr(pins, 'is_owner', lambda user: False)
    assert pins.sync(LIBRARY, SERVER, now=2000)['gone'] == 0 and pins.references()[0] == {'10'}


def test_leave_taken_back_while_the_list_was_read_is_respected(home, monkeypatch):
    home.lists['ben'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    pins.sync(LIBRARY, SERVER, now=1000)
    monkeypatch.setattr(pins, 'may_read', lambda user: False)      # pressed "stop" meanwhile
    assert pins.sync(LIBRARY, SERVER, now=2000)['gone'] == 1 and 'ben' not in pins.load()


def test_an_unreadable_mapping_or_file_never_means_nothing_is_pinned(home, monkeypatch):
    home.lists['ann'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    pins.sync(LIBRARY, SERVER, now=1000)
    monkeypatch.setattr(pins, 'everyone', lambda: [])
    assert pins.sync(LIBRARY, SERVER, now=2000) == {'new': 0, 'gone': 0} and pins.references()[0] == {'10'}
    monkeypatch.setattr(pins, 'everyone', lambda: ['ann'])
    (home.folder / 'pins.json').write_text('{broken')
    with pytest.raises(ValueError):
        pins.kept_by()
    with pytest.raises(ValueError):
        pins.sync(LIBRARY, SERVER, now=3000)
    assert (home.folder / 'pins.json').read_text() == '{broken'


# -- the background run ----------------------------------------------------------------

@pytest.fixture
def bot(home, monkeypatch):
    import discord_bot
    monkeypatch.setattr(discord_bot, 'CYCLE_RUNNING', False)
    monkeypatch.setattr(discord_bot, '_any_cycle_running_file', lambda: False)
    monkeypatch.setattr(discord_bot, '_ARL_STALE_FLAG', '/nonexistent/flag')
    monkeypatch.setattr(discord_bot, '_pins_wanted', asyncio.Event())
    monkeypatch.setattr(discord_bot, '_pins_sync', lambda: pins.sync(LIBRARY, SERVER))
    monkeypatch.setattr(pins, 'room_left', lambda folder: True)

    async def refresh(plex_user):
        pass
    monkeypatch.setattr(discord_bot, 'refresh_plex_library', refresh)
    home.lists['ann'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    return discord_bot


def test_the_background_run_gets_each_missing_song_once(bot, monkeypatch):
    asked = []

    async def download(plex_user, artist, title, album, url, source, request_context=None, discord_user=None):
        asked.append((title, source, 'deezer_track=' in request_context))
        return (False, 'queue', {'success': False, 'error': 'not found'}) if title == 'Lantern' else (True, 'immediate', {})
    monkeypatch.setattr(bot, 'try_immediate_download', download)
    asyncio.run(bot._pins_once())
    # One that isn't found doesn't hold up the next, and is tried again on another run.
    assert asked == [('Lantern', 'pinned', True), ('Snow', 'pinned', True)]
    assert pins.summary('ann')[0]['to_get'] == 1 and pins.summary('ann')[0]['got'] == 1


def test_a_busy_downloader_or_a_full_disk_waits(bot, monkeypatch):
    async def busy(*a, **k):
        return False, 'queue', None
    monkeypatch.setattr(bot, 'try_immediate_download', busy)
    asyncio.run(bot._pins_once())
    assert pins.summary('ann')[0]['to_get'] == 2
    assert all(s['tries'] == 0 for s in next(iter(pins.load()['ann']['pins'].values()))['songs'].values())

    async def never(*a, **k):
        raise AssertionError('nothing is downloaded on a full disk')
    monkeypatch.setattr(bot, 'try_immediate_download', never)
    monkeypatch.setattr(pins, 'room_left', lambda folder: False)
    asyncio.run(bot._pins_once())
    assert pins.summary('ann')[0]['to_get'] == 2


def test_the_pins_command_shows_how_far_they_are(bot):
    pins.sync(LIBRARY, SERVER)
    text = bot._pins_embed('ann').description
    assert 'Quiet Harbor — Sora Vale' in text and '2 to go' in text
    assert 'Pin to Home' in bot._pins_embed('cai').description


def test_state_files_are_private(home):
    home.lists['ann'] = [item('album', 10, 'Quiet Harbor', 'Sora Vale', 'plex://album/q')]
    pins.sync(LIBRARY, SERVER, now=1000)
    assert os.stat(home.folder / 'pins.json').st_mode & 0o077 == 0
    assert json.loads((home.folder / 'pins.json').read_text())['ann']['pins']
