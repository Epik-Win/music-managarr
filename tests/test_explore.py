""""Explore Different Taste": a song of another kind of music, when there is one worth it."""
import asyncio
import random
import time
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


def track(key, artist, title, genre='', plays=0, skips=0, rating=0):
    return NS(ratingKey=key, title=title, grandparentTitle=artist, originalTitle='', grandparentRatingKey=artist,
              parentRatingKey=genre, viewCount=plays, skipCount=skips, userRating=rating,
              lastViewedAt=datetime.fromtimestamp(NOW) if plays else None, addedAt=None,
              media=[NS(parts=[NS(file=f'/music/albums/{artist}/{title}.mp3')])])


def profile(tracks):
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
    (('Unknown', 'Folk'), 'Folk'), (('Reggaeton',), 'Latin'), (('Reggae/Dancehall',), 'Reggae'), (('Easy Listening',), 'Jazz'),
    (('Stage & Screen',), 'Soundtracks'), (('Asian Music',), 'World'), (('International',), 'World'),
    (('International Pop',), 'Pop & rock'), (('Holiday',), None), ((), None)])
def test_a_song_belongs_to_the_first_kind_its_genres_name(genres, kind):
    assert explore.kind_of(genres) == kind


def test_a_kind_is_theirs_open_or_left_alone():
    tracks = loved() + [track(i, f'Jazz Act {i}', f'J{i}', 'Jazz', skips=3) for i in range(1, 7)] \
        + [track(20 + i, f'Country Act {i}', f'C{i}', 'Country', plays=1) for i in range(3)]
    kinds = explore.survey(profile(tracks))
    assert kinds['Rap'].theirs and kinds['Jazz'].left_alone and not kinds['Jazz'].theirs
    assert (kinds['Country'].tried, kinds['Country'].took) == (3, 3)
    assert not any(kinds[k].theirs or kinds[k].left_alone for k in ('Country', 'Blues', 'Folk'))


def test_songs_taken_out_unheard_count_against_their_kind():
    p = profile(loved())
    before, after = explore.survey(p), explore.survey(p, [{'kind': 'Jazz'}] * 5 + [{'kind': ''}])
    assert not before['Jazz'].left_alone and after['Jazz'].left_alone and not after['Blues'].left_alone


def test_a_song_counts_for_the_kind_it_was_chosen_for():
    song = track(1, 'Act A', 'Slow', 'Pop/Rock', plays=2)
    kinds = explore.survey(profile(loved() + [song]), brought=[{'file': taste.file_of(song), 'kind': 'Blues'}])
    assert (kinds['Blues'].tried, kinds['Blues'].took, kinds['Pop & rock'].tried) == (1, 1, 0)


# -- which song -----------------------------------------------------------------------------

class Music:
    """YouTube Music's radios and Deezer's genres of a small world: `songs` is
    {(artist, title): (loved songs whose radio plays it, Deezer genres, plays)}."""

    def __init__(self, songs, known_for=None):
        self.songs, self.known, self.asked = songs, known_for or {}, []

    def radio(self, artist, title):
        self.asked.append((artist, title))
        n = int(title.split()[-1])
        return [{'artist': a, 'title': t, 'album': 'Unknown'} for (a, t), (loved_songs, _g, _p) in self.songs.items()
                if n in loved_songs]

    def get(self, path, **params):
        genres = {t: g for (_a, t), (_l, g, _p) in self.songs.items()}
        if path == '/search':
            artist, title = params['q'].split('"')[1::2]
            return {'data': [{'artist': {'name': a, 'id': a}, 'album': {'id': t}, 'rank': plays}
                             for (a, t), (_l, _g, plays) in self.songs.items() if (a, t) == (artist, title)]}
        kind, what = path.strip('/').split('/')[:2]
        if kind == 'artist':
            return {'data': [{'album': {'id': g}} for g in self.known.get(what, [t for a, t in self.songs if a == what])]}
        return {'genres': {'data': [{'name': g} for g in genres.get(what, (what,))]}}


@pytest.fixture(autouse=True)
def quick(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setattr(explore, 'VOTES', 3)


def look(songs, tracks=(), known_for=None, **more):
    music, p = Music(songs, known_for), profile(loved() + list(tracks))
    return explore.ideas(p, explore.survey(p), explore.Lookups(music.radio), explore.Deezer(music.get), random.Random(1), **more)


def names(found):
    return [(s['artist'], s['kind']) for s in found]


def test_only_a_song_several_loved_artists_lead_to_is_offered():
    assert look({('Sora Vale', 'Tides'): ((1, 2), ('Country',), 900)}) == []
    (song,) = look({('Sora Vale', 'Tides'): ((1, 2, 3), ('Country',), 5)})
    assert (song['title'], song['kind'], song['file']) == ('Tides', 'Country', '') and len(song['like']) == 3


def test_three_songs_of_one_loved_artist_are_one_voice():
    same = [track(200 + i, 'Fan Act', f'Loved {20 + i}', 'Rap', plays=5) for i in range(3)]
    assert look({('Sora Vale', 'Tides'): ((20, 21, 22), ('Country',), 5)}, same) == []


def test_a_song_made_together_is_no_other_voice():
    joint = [track(300, 'Fan Act 7 & Sora Vale', 'Loved 30', 'Rap', plays=5), track(301, 'Fan Act 100 x Friend', 'Loved 31', 'Rap', plays=5)]
    assert look({('Sora Vale', 'Tides'): ((0, 1, 30), ('Country',), 5)}, joint) == []             # with the artist
    assert look({('Sora Vale', 'Tides'): ((0, 1, 31), ('Country',), 5)}, joint) == []             # with Fan Act 100, a voice already
    assert look({('Sora Vale', 'Tides'): ((0, 1, 2), ('Country',), 5)}, joint)


def test_most_led_to_first_then_best_known_other_kinds_than_those_waiting_before():
    songs = {('Act A', 'One'): ((1, 2, 3), ('Country',), 9), ('Act B', 'Two'): ((1, 2, 3, 4), ('Country',), 1),
             ('Act C', 'Three'): ((1, 2, 3), ('Jazz',), 50)}
    assert names(look(songs)) == [('Act B', 'Country'), ('Act C', 'Jazz'), ('Act A', 'Country')]
    waiting = [{'artist': 'X', 'title': 'x', 'kind': 'Country'}]
    assert names(look(songs, waiting=waiting))[0] == ('Act C', 'Jazz')


def test_it_must_really_be_another_kind():
    three = (1, 2, 3)
    assert look({('Act A', 'One'): (three, ('Rap/Hip Hop', 'Jazz'), 1)}) == []             # half of what they like
    assert names(look({('Act A', 'One'): (three, ('Rock', 'Blues'), 1)})) == [('Act A', 'Blues')]
    assert look({('Act A', 'One'): (three, ('Jazz',), 1)}, known_for={'Act A': ['Rock', 'Pop', 'Jazz']}) == []
    assert look({('Act A', 'One'): (three, ('Christian',), 1)}) == [] and look({('Act A', 'One'): (three, (), 1)}) == []


def test_what_is_never_offered():
    three = (1, 2, 3)
    songs = {(f'Act {n}', title): (three, ('Jazz',), 1) for n, title in enumerate(('Heard', 'Santa Is Here', 'Song (Live)', 'No', 'Gone', 'Fine'))}
    found = look(songs, [track(1, 'Act 0', 'Heard', 'Jazz', plays=1), track(2, 'Act 5', 'Fine', 'Jazz')],
                 artists_out={taste.artist_key('Act 3')}, songs_out={taste.song_key('Act 4', 'Gone')})
    assert [s['artist'] for s in found] == ['Act 5'] and found[0]['file'].endswith('/Act 5/Fine.mp3')       # here, never heard


def test_answers_are_kept_a_while_but_an_outage_is_no_answer():
    music, up = Music({('Act A', 'One'): ((1,), ('Jazz',), 1)}), [False]
    asked = explore.Lookups(lambda a, t: music.radio(a, t) if up[0] else [], lambda: up[0], now=at(1))
    assert asked.radio('Fan', 'Loved 1') == [] and asked.radios == {}
    up[0] = True
    assert asked.radio('Fan', 'Loved 1')[0]['artist'] == 'Act A'
    asked.save()
    for day, times in ((3, 1), (1 + explore.RADIO_DAYS, 2)):
        explore.Lookups(music.radio, now=at(day)).radio('Fan', 'Loved 1')
        assert len(music.asked) == times


def test_no_more_radios_than_a_night_allows(monkeypatch):
    monkeypatch.setattr(explore, 'RADIOS_A_NIGHT', 4)
    music = Music({})
    p = profile(loved())
    explore.ideas(p, explore.survey(p), explore.Lookups(music.radio), explore.Deezer(music.get), random.Random(1))
    assert len(music.asked) == 4


def test_deezer_asked_too_fast_is_asked_again(monkeypatch):
    import requests
    answers = [{'error': {'code': explore.TOO_FAST}}, {'data': [1]}, {'error': {'code': 800}}]
    monkeypatch.setattr(explore.time, 'sleep', lambda s: None)
    monkeypatch.setattr(requests, 'get', lambda *a, **k: NS(json=lambda: answers.pop(0)))
    assert explore._deezer('/x') == {'data': [1]} and explore._deezer('/x') == {}


# -- the daily pass and the song of the night ---------------------------------------------------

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



SONGS = {('Act A', 'One'): ((1, 2, 3, 4), ('Country',), 1), ('Act B', 'Two'): ((1, 2, 3), ('Jazz',), 1)}


@pytest.fixture
def ann(monkeypatch):
    monkeypatch.setattr(taste, 'listened_test', lambda *a: lambda t: bool(t.viewCount or t.skipCount or t.userRating))
    monkeypatch.setattr(pinned_playlists, 'turned_down', lambda user: (set(), set()))
    tracks, lists, music = loved(), [], Music(dict(SONGS))
    server = NS(playlists=lambda: [p for p in lists if not p.deleted])

    def refresh(now=NOW):
        return explore.refresh(None, server, 'Music', 'ann', True, now=now, read=({}, profile(tracks)),
                               lookups=explore.Lookups(music.radio, now=now), deezer=explore.Deezer(music.get))

    def first_song():
        """The night's song is downloaded, in Plex and in the playlist."""
        refresh()
        chosen = explore.load()['ann']['next'][0]
        song = track(900, chosen['artist'], chosen['title'], chosen['kind'])
        explore.settled('ann', chosen, taste.file_of(song), now=NOW)
        tracks.append(song)
        lists.append(Playlist(explore.playlist_name(), [song]))
        return song
    return NS(refresh=refresh, lists=lists, tracks=tracks, music=music, first_song=first_song)


@pytest.fixture
def bot(ann, monkeypatch):
    import discord_bot
    import library_state
    import pins
    monkeypatch.setattr(discord_bot, 'CYCLE_RUNNING', False)
    monkeypatch.setattr(discord_bot, '_any_cycle_running_file', lambda: False)
    monkeypatch.setattr(discord_bot, '_ARL_STALE_FLAG', '/nonexistent/flag')
    monkeypatch.setattr(pins, 'room_left', lambda folder: True)
    monkeypatch.setattr(pinned_playlists, 'PLAYLIST_HOUR', 0)
    marked, placed, asked, fails = [], [], [], set()

    async def download(user, artist, title, album, url, source, request_context=None, discord_user=None, pick=False):
        assert pick and source == 'explore'
        asked.append(artist)
        return (False, 'queue', {'success': False}) if artist in fails \
            else (True, 'immediate', {'file_path': f'/music/albums/{artist}/{title}.mp3'})
    monkeypatch.setattr(discord_bot, 'try_immediate_download', download)
    monkeypatch.setattr(library_state, 'mark', lambda path, state: marked.append((path, state)))
    monkeypatch.setattr(playlist_keeper, '_add_places', placed.extend)
    return NS(module=discord_bot, marked=marked, placed=placed, asked=asked, fails=fails,
              night=lambda: asyncio.run(discord_bot._explore_once()))


def test_a_night_brings_one_song_the_next_best_when_it_cannot_be_had(ann, bot):
    bot.fails.add('Act A')
    ann.refresh(time.time())
    bot.night()
    bot.night()
    assert bot.asked == ['Act A', 'Act B'] and bot.marked == [('/music/albums/Act B/Two.mp3', 'probation')]
    (place,) = bot.placed
    assert (place['playlist'], place['path'], place['create']) == ('Explore Different Taste', '/music/albums/Act B/Two.mp3', True)
    assert ann.refresh(time.time()) == 1 and explore.due() == []                   # its place is taken before Plex shows it


def test_a_song_the_library_has_is_not_downloaded(ann, bot, tmp_path):
    ann.refresh(time.time())
    here = tmp_path / 'One.mp3'
    here.write_text('x')
    with explore._state() as state:
        state[0]['ann']['next'][0]['file'] = str(here)
    bot.night()
    assert bot.asked == [] and bot.marked == [] and bot.placed[0]['path'] == str(here)


def test_nothing_is_added_on_a_night_without_a_song_worth_it(ann, bot):
    ann.music.songs = {('Act A', 'One'): ((1, 2), ('Country',), 1)}
    assert ann.refresh(time.time()) == 0 and explore.due() == []
    bot.night()
    assert bot.asked == [] and bot.placed == [] and ann.lists == []


def test_a_busy_downloader_costs_no_turn(ann, bot, monkeypatch):
    async def busy(*a, **k):
        return False, 'lock_timeout', None
    monkeypatch.setattr(bot.module, 'try_immediate_download', busy)
    ann.refresh()
    bot.night()
    assert explore.due() == ['ann'] and bot.placed == []


def test_a_song_stays_until_heard_and_says_why_it_is_there(ann):
    song = ann.first_song()
    assert ann.refresh(at(2)) == 1 and ann.lists[0].songs == [song]
    text = ann.lists[0].summary
    assert text.startswith('MusicAI · Music unlike what you usually play') and 'Act A – One (country): people who play Fan Act' in text
    song.viewCount, song.lastViewedAt = 1, datetime.fromtimestamp(NOW)
    assert ann.refresh(at(3)) == 0 and ann.lists[0].deleted


def test_the_description_comes_with_the_song(ann, monkeypatch):
    import library_review
    ann.refresh()
    song = track(900, 'Act A', 'One', 'Country')
    explore.settled('ann', explore.load()['ann']['next'][0], taste.file_of(song), now=NOW)
    server = NS(playlists=lambda: ann.lists,
                createPlaylist=lambda title, items: ann.lists.append(Playlist(title, items)) or ann.lists[-1])
    monkeypatch.setattr(library_review, 'plex_tracks_by_path', lambda section: {taste.file_of(song): song})
    monkeypatch.setattr(playlist_keeper, '_last_listed', 0.0)
    assert playlist_keeper.settle(lambda user: server, None, now=NOW) == 1
    assert 'Act A – One (country): people who play Fan Act' in ann.lists[0].summary


def test_a_song_taken_out_never_comes_back_nor_its_artist(ann):
    ann.first_song()
    ann.refresh(at(2))
    ann.lists[0].songs = []
    ann.music.songs[('Act A', 'Another')] = ((1, 2, 3, 4, 5), ('Country',), 99)
    ann.refresh(at(9))
    mine = explore.load()['ann']
    assert [o['title'] for o in mine['out']] == ['One'] and [s['artist'] for s in mine['next']] == ['Act B']


def test_a_full_playlist_or_an_unknown_taste_looks_for_nothing(ann, monkeypatch):
    monkeypatch.setattr(explore, 'SIZE', 1)
    explore.settled('ann', {'kind': 'Jazz', 'artist': 'Z', 'title': 'z', 'like': []}, '/music/z.mp3', now=NOW)
    assert ann.refresh() == 1 and ann.music.asked == []
    monkeypatch.setattr(explore, 'SIZE', 9)
    monkeypatch.setattr(taste, 'MIN_LOVED', 500)
    assert ann.refresh() == 1 and ann.music.asked == []


def test_once_a_night_from_the_hour_on(ann, monkeypatch):
    ann.refresh(at(1))
    assert explore.due(at(1, pinned_playlists.PLAYLIST_HOUR)) == ['ann'] and explore.due(at(1, 0)) == []
    explore.settled('ann', now=at(1, 4))
    ann.refresh(at(1, 5))
    assert explore.due(at(1, 23)) == [] and explore.due(at(2, 4)) == ['ann']
    monkeypatch.setenv('ENABLE_EXPLORE_PLAYLIST', 'false')
    assert explore.due(at(2, 4)) == []


def test_it_is_no_choice_of_the_listeners_and_a_pin_does_not_grow_it():
    assert 'Explore Different Taste' in taste.automatic_playlists()
    mine = [Playlist('Explore Different Taste', [track(1, 'A', 'a')]), Playlist('Mine', [track(2, 'B', 'b')])]
    assert taste.own_playlist_songs(NS(playlists=lambda: mine)) == {'2'}
    assert pinned_playlists.home_of('Explore Different Taste', False) == (None, False)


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
