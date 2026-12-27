""""Explore Different Taste": kinds of music a listener has hardly tried."""
import asyncio
from datetime import datetime
from types import SimpleNamespace as NS

import pytest

import explore
import pinned_playlists
import playlist_keeper
import taste


def at(day, hour=12):
    return datetime(2031, 5, day, hour).timestamp()


NOW = at(1)


def track(key, artist, title, genre='', plays=0, skips=0, rating=0, known=0):
    return NS(ratingKey=key, title=title, grandparentTitle=artist, originalTitle='', grandparentRatingKey=artist,
              parentRatingKey=genre, viewCount=plays, skipCount=skips, userRating=rating, ratingCount=known,
              lastViewedAt=datetime.fromtimestamp(NOW) if plays else None, addedAt=None,
              media=[NS(parts=[NS(file=f'/music/albums/{artist}/{title}.mp3')])])


def profile(tracks, near=None):
    songs = []
    for t in tracks:
        song = taste.song_from_plex(t)
        song.genres = tuple(g for g in str(t.parentRatingKey).split(';') if g)
        songs.append(song)
    return taste.build('ann', songs, now=NOW)


def loved(n=12, genre='Rap', start=100):
    return [track(start + i, f'Fan Act {start + i}', f'Loved {i}', genre, plays=5) for i in range(n)]


# -- kinds of music -----------------------------------------------------------------------

@pytest.mark.parametrize('genres, kind', [
    (('Rap/Hip Hop',), 'Rap'), (('Pop/Rock', 'Country'), 'Pop & rock'), (('Country/Pop',), 'Country'),
    (('Unknown', 'Folk'), 'Folk'), (('Reggaeton',), 'Latin'), (('Reggae/Dancehall',), 'Reggae'), (('Vocal Jazz',), 'Jazz'),
    (('Stage & Screen',), 'Soundtracks'), (('Asian Music',), 'World'), (('Holiday',), None), ((), None)])
def test_a_song_belongs_to_the_first_kind_its_genres_name(genres, kind):
    assert explore.kind_of(genres) == kind


def test_a_kind_is_theirs_open_or_left_alone():
    tracks = loved() + [track(i, f'Jazz Act {i}', f'J{i}', 'Jazz', skips=3) for i in range(1, 10)] \
        + [track(20 + i, f'Country Act {i}', f'C{i}', 'Country', plays=1) for i in range(3)]
    kinds = explore.survey(profile(tracks))
    assert kinds['Rap'].theirs and kinds['Jazz'].left_alone and not kinds['Jazz'].theirs
    assert (kinds['Country'].tried, kinds['Country'].took) == (3, 3)
    order = [k.name for k in explore.open_kinds(kinds)]
    assert order[0] == 'Country' and 'Blues' in order and not {'Rap', 'Jazz'} & set(order)


def test_songs_taken_out_unheard_count_against_their_kind():
    p = profile(loved())
    before, after = explore.survey(p), explore.survey(p, [{'kind': 'Jazz'}] * 8 + [{'kind': ''}])
    assert not before['Jazz'].left_alone and after['Jazz'].left_alone and not after['Blues'].left_alone


def test_a_downloaded_song_counts_for_the_kind_it_was_chosen_for():
    song = track(1, 'Act A', 'Slow', 'Pop/Rock', plays=2)
    kinds = explore.survey(profile(loved() + [song]), brought=[{'file': taste.file_of(song), 'kind': 'Blues'}])
    assert (kinds['Blues'].tried, kinds['Blues'].took, kinds['Pop & rock'].tried) == (1, 1, 0)


# -- which songs ----------------------------------------------------------------------------

def test_the_mix_of_close_and_well_known_wins():
    p = profile(loved() + [track(1, 'Near Act', 'Close', 'Jazz', known=10), track(2, 'Big Act', 'Famous', 'Jazz', known=900),
                           track(3, 'Both Act', 'Both', 'Jazz', known=800), track(4, 'Odd Act', 'Neither', 'Jazz', known=1)])
    found = explore.candidates(p, {'1': 3.0, '2': 0.1, '3': 4.0}, {'1': 10, '2': 900, '3': 800, '4': 1})
    assert found['Jazz'] == ['3', '1', '2'] or found['Jazz'] == ['3', '2', '1']         # the last on both counts is left out


def test_what_is_never_offered():
    p = profile(loved() + [
        track(1, 'Act A', 'Fine', 'Jazz'), track(2, 'Act B', 'Heard', 'Jazz', plays=1), track(3, 'Act C', 'Song (Live)', 'Jazz'),
        track(4, 'Act D', 'Santa Is Here', 'Jazz'), track(5, 'Act E', 'Hymn', 'Jazz;Religious'), track(6, 'Act F', 'Tale', 'Jazz;Holiday'),
        track(7, 'Act G', 'Bad', 'Jazz', rating=2), track(8, 'Act G', 'Another', 'Jazz'), track(9, 'Act H', 'Turned down', 'Jazz'),
        track(10, 'Act I', 'Elsewhere', 'Jazz')])
    assert explore.candidates(p, {}, {}, {taste.artist_key('Act H')}, {'10'})['Jazz'] == ['1']


def test_a_song_half_of_a_kind_they_like_comes_later():
    p = profile(loved() + [track(1, 'Act A', 'Half', 'Country;Rap'), track(2, 'Act B', 'Whole', 'Country')])
    assert explore.candidates(p, {'1': 0.5}, {})['Country'] == ['1', '2']
    assert explore.candidates(p, {}, {}, theirs={'Rap'})['Country'] == ['2', '1']


def test_kinds_take_turns_one_song_per_artist():
    names = ('Jazz', 'Blues', 'Country', 'Folk', 'Latin')
    tracks = [track(100 * n + i, f'{name} Act {i // 2}', f'{name} {i}', name) for n, name in enumerate(names, 1) for i in range(10)]
    p = profile(tracks)
    found = {name: [str(100 * n + i) for i in range(10)] for n, name in enumerate(names, 1)}
    order = [explore.Kind(name) for name in names]
    picked = explore.fill(order, found, p, 11)
    assert [k for k, _ in picked[:5]] == ['Jazz', 'Blues', 'Country', 'Folk', 'Jazz']
    assert len({p.by_key[key].artist for _k, key in picked}) == len(picked) == 11
    picked = explore.fill(order, found, p, 3, [('Jazz', 'Jazz Act 0'), ('Jazz', 'x'), ('Jazz', 'y'), ('Blues', 'z')])
    assert [k for k, _ in picked] == ['Country', 'Folk', 'Blues']
    few = explore.fill(order, dict(found, Jazz=found['Jazz'][:1], Blues=[]), p, 12)
    assert {k for k, _ in few} == {'Jazz', 'Country', 'Folk', 'Latin'}             # the next kind steps in


# -- the daily pass ---------------------------------------------------------------------------

class Playlist:
    playlistType, smart, summary, deleted = 'audio', False, '', False

    def __init__(self, title, songs):
        self.title, self.songs = title, list(songs)

    def items(self):
        return list(self.songs)

    def addItems(self, songs):
        self.songs += songs

    def removeItems(self, songs):
        self.songs = [s for s in self.songs if s not in songs]

    def editSummary(self, text):
        self.summary = text

    def delete(self):
        self.deleted = True


@pytest.fixture
def ann(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('EXPLORE_NEW_SONGS', 'true')
    monkeypatch.setattr(taste, 'listened_test', lambda *a: lambda t: bool(t.viewCount or t.skipCount or t.userRating))
    monkeypatch.setattr(taste, 'song_neighbours', lambda server, *a: lambda key: [])
    monkeypatch.setattr(pinned_playlists, 'turned_down', lambda user: (set(), set()))
    tracks = loved() + [track(n * 10 + i, f'{name} Act {i}', f'{name} {i}', name, known=100 - i)
                        for n, name in enumerate(('Jazz', 'Blues', 'Country', 'Folk', 'Latin'), 1) for i in range(6)]
    lists = []

    def create(title, items):
        lists.append(Playlist(title, items))
        return lists[-1]
    server = NS(playlists=lambda: [p for p in lists if not p.deleted], createPlaylist=create)

    def refresh(now=NOW):
        read = ({str(t.ratingKey): t for t in tracks}, profile(tracks))
        return explore.refresh(None, server, 'Music', 'ann', True, now=now, read=read)
    return NS(refresh=refresh, lists=lists, tracks=tracks, server=server)


def test_filled_from_the_library_with_a_place_left_for_a_new_song(ann):
    assert ann.refresh() == explore.SIZE - 1
    (playlist,) = ann.lists
    assert playlist.title == 'Explore Different Taste' and playlist.summary.startswith('MusicAI · Kinds of music')
    assert not any(t.viewCount for t in playlist.songs)
    assert explore.load()['ann']['next']['kind'] in {'Reggae', 'World'}        # none here yet


def test_songs_stay_until_heard_and_a_full_playlist_gets_nothing_new(ann, monkeypatch):
    monkeypatch.setenv('EXPLORE_NEW_SONGS', 'false')
    assert ann.refresh() == explore.SIZE and explore.load()['ann']['next'] is None
    first = list(ann.lists[0].songs)
    assert ann.refresh(at(2)) == explore.SIZE and ann.lists[0].songs == first
    first[0].viewCount = 1
    first[0].lastViewedAt = datetime.fromtimestamp(NOW)
    assert ann.refresh(at(3)) == explore.SIZE and len(ann.lists) == 1
    assert ann.lists[0].songs[:-1] == first[1:] and ann.lists[0].songs[-1] not in first


def test_a_song_taken_out_never_comes_back_nor_its_artist(ann):
    ann.refresh()
    gone = ann.lists[0].songs.pop(0)
    ann.tracks.append(track(999, gone.grandparentTitle, 'Another', gone.parentRatingKey, known=5000))
    ann.refresh(at(2))
    assert [o['title'] for o in explore.load()['ann']['out']] == [gone.title]
    assert gone.grandparentTitle not in {t.grandparentTitle for t in ann.lists[0].songs}


def test_songs_waiting_in_another_automatic_playlist_are_not_offered_twice(ann):
    ann.lists.append(Playlist('Picked for You', [t for t in ann.tracks if t.parentRatingKey in ('Jazz', 'Blues')]))
    ann.refresh()
    assert not {t.parentRatingKey for t in ann.lists[1].songs} & {'Jazz', 'Blues'}


def test_no_playlist_for_a_taste_not_known_yet_or_once_nothing_is_left(ann, monkeypatch):
    monkeypatch.setattr(taste, 'MIN_LOVED', 500)
    assert ann.refresh() == 0 and ann.lists == []
    monkeypatch.setattr(taste, 'MIN_LOVED', 10)
    ann.refresh()
    for song in ann.lists[0].songs:
        song.skipCount = 1
    monkeypatch.setattr(taste, 'MIN_LOVED', 500)
    assert ann.refresh(at(2)) == 0 and ann.lists[0].deleted


def test_it_is_no_choice_of_the_listeners():
    assert 'Explore Different Taste' in taste.automatic_playlists()
    mine = [Playlist('Explore Different Taste', [track(1, 'A', 'a')]), Playlist('Mine', [track(2, 'B', 'b')])]
    assert taste.own_playlist_songs(NS(playlists=lambda: mine)) == {'2'}
    assert pinned_playlists.home_of('Explore Different Taste', False) == ('Explore Different Taste', False)


# -- the new song of the night -------------------------------------------------------------------

class Radio:
    def __init__(self, *songs):
        self.songs = songs

    def song_radio(self, artist, title):
        return [{'artist': a, 'title': t, 'album': 'X', 'source': 'ytmusic_radio'} for a, t in self.songs]

    def artist_radio(self, artist):
        return []


def deezer(genres, chart=(), ranks=None):
    """Deezer's answers: {artist: genre}, the genre's chart, {artist: plays}."""
    def get(path, **params):
        if path.startswith('/chart/'):
            return {'data': [{'artist': {'name': a}, 'title': t} for a, t in chart]}
        if path == '/search':
            artist = params['q'].split('"')[1]
            return {'data': [{'album': {'id': artist}, 'rank': (ranks or {}).get(artist, 1)}]} if artist in genres else {}
        return {'genres': {'data': [{'name': g} for g in genres[path.split('/')[-1]].split(';')]}}
    return get


def wants(kind, seeds, **more):
    with explore._state() as state:
        state[0]['ann'] = dict(more, next={'kind': kind, 'seeds': seeds})


EMPTY = NS(searchTracks=lambda: [])


def test_a_new_song_is_of_the_kind_being_explored_the_best_known_first(ann):
    wants('Jazz', [[f'Seed {i}', 'S'] for i in range(6)], out=[{'artist': 'Gone Act', 'title': 'x', 'kind': 'Jazz'}])
    radio = Radio(('Drift Act', 'Pop Song'), ('Quiet Act', 'Low'), ('Famous Act', 'High'), ('Gone Act', 'No'), ('Nobody', 'Unlisted'))
    get = deezer({'Drift Act': 'Pop', 'Quiet Act': 'Jazz', 'Famous Act': 'Jazz', 'Gone Act': 'Jazz'}, ranks={'Famous Act': 99})
    assert [s['artist'] for s in explore.ideas('ann', EMPTY, radio, get)] == ['Famous Act', 'Quiet Act']


def test_a_kind_the_library_lacks_starts_from_its_best_known_songs(ann):
    wants('Blues', [])
    get = deezer({'Chart Act': 'Rock;Blues', 'Other Act': 'Soul & Funk'},
                 chart=[('Chart Act', 'Slow'), ('Other Act', 'Fast'), ('Chart Act', 'Christmas Slow')])
    assert [(s['title'], s['seeds']) for s in explore.ideas('ann', EMPTY, Radio(), get)] == [('Slow', 0)]
    owned = NS(searchTracks=lambda: [track(1, 'Chart Act', 'Slow')])
    assert explore.ideas('ann', owned, Radio(), get) == []


@pytest.fixture
def bot(ann, monkeypatch):
    import discord_bot
    import library_state
    monkeypatch.setattr(discord_bot, 'CYCLE_RUNNING', False)
    monkeypatch.setattr(discord_bot, '_any_cycle_running_file', lambda: False)
    monkeypatch.setattr(discord_bot, '_ARL_STALE_FLAG', '/nonexistent/flag')
    import pins
    monkeypatch.setattr(pins, 'room_left', lambda folder: True)
    monkeypatch.setattr(pinned_playlists, 'PLAYLIST_HOUR', 0)
    monkeypatch.setattr(discord_bot, '_explore_ideas', lambda user: [
        {'artist': a, 'title': 'Song', 'album': '', 'like': ('Seed', 'S'), 'seeds': 2} for a in ('First Act', 'Second Act')])
    marked, placed = [], []
    monkeypatch.setattr(library_state, 'mark', lambda path, state: marked.append((path, state)))
    monkeypatch.setattr(playlist_keeper, '_add_places', placed.extend)
    return NS(module=discord_bot, marked=marked, placed=placed)


def test_a_night_brings_one_new_song_which_the_next_pass_counts_as_waiting(ann, bot, monkeypatch):
    async def download(user, artist, title, album, url, source, request_context=None, discord_user=None, pick=False):
        assert pick and source == 'explore'
        return (True, 'immediate', {'file_path': f'/music/albums/{artist}/{title}.mp3'}) if artist == 'Second Act' \
            else (False, 'queue', {'success': False})
    monkeypatch.setattr(bot.module, 'try_immediate_download', download)
    ann.refresh(datetime.now().timestamp())
    kind = explore.load()['ann']['next']['kind']
    asyncio.run(bot.module._explore_once())
    asyncio.run(bot.module._explore_once())
    (place,) = bot.placed
    assert (place['playlist'], place['path'], place['create']) == ('Explore Different Taste', '/music/albums/Second Act/Song.mp3', True)
    assert bot.marked == [('/music/albums/Second Act/Song.mp3', 'probation')]
    assert ann.refresh(datetime.now().timestamp()) == explore.SIZE                 # its place is taken before Plex shows it
    mine = explore.load()['ann']
    assert mine['next'] is None and kind in mine['last_new'] and explore.due() == []


def test_a_busy_downloader_costs_no_turn(ann, bot, monkeypatch):
    async def busy(*a, **k):
        return False, 'lock_timeout', None
    monkeypatch.setattr(bot.module, 'try_immediate_download', busy)
    ann.refresh()
    asyncio.run(bot.module._explore_once())
    assert explore.due() == ['ann'] and bot.placed == []


def test_each_night_another_kind(ann):
    ann.refresh()
    first = explore.load()['ann']['next']['kind']
    explore.settled('ann', first, now=at(1, 3))
    ann.lists[0].songs[0].skipCount = 1
    ann.refresh(at(2))
    assert explore.load()['ann']['next']['kind'] != first
    assert explore.due(at(2, pinned_playlists.PLAYLIST_HOUR)) == ['ann'] and explore.due(at(1, 23)) == []


def test_both_taste_playlists_read_each_user_once(monkeypatch):
    import fix_metadata_daemon as daemon
    import users
    monkeypatch.setattr(users, 'plex_usernames', lambda mapping: ['ann', 'ben'])
    monkeypatch.setattr(daemon, '_server_for', lambda admin, names, user: user)
    monkeypatch.setattr(daemon, 'is_due', lambda *a: True)
    ran, read, made = [], [], []
    monkeypatch.setattr(daemon, 'write_last_run', lambda key, when: ran.append(key))
    monkeypatch.setattr(taste, 'read_listener', lambda admin, server, section, user, is_admin: read.append(user) or user)

    def for_you(admin, server, section, user, is_admin, read):
        raise RuntimeError('Plex is busy')
    monkeypatch.setattr(taste, 'refresh_for_you', for_you)
    monkeypatch.setattr(explore, 'refresh', lambda admin, server, section, user, is_admin, read: made.append((user, is_admin, read)))
    daemon.picked_for_you_if_due(None, {}, 'Music', 86400)
    assert read == ['ann', 'ben'] and made == [('ann', True, 'ann'), ('ben', False, 'ben')]
    assert ran == [daemon.FOR_YOU_KEY, daemon.EXPLORE_KEY]
