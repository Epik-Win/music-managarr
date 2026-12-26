"""pinned_playlists: one new song a night for a playlist pinned in Plexamp."""
import asyncio
import random
import sqlite3
from datetime import datetime
from types import SimpleNamespace as NS

import pytest

import pinned_playlists as pp
import pins
import playlist_info
import playlist_keeper
import taste

SERVER = 'abc123'


def at(day, hour=12):
    return datetime(2031, 5, day, hour).timestamp()


def track(key, artist, title, rating=0, file=None):
    return NS(ratingKey=key, grandparentTitle=artist, originalTitle='', title=title, userRating=rating,
              media=[NS(parts=[NS(file=file or f'/music/albums/{artist}/{title}.mp3')])], parentRatingKey=0, grandparentRatingKey=0)


class Playlist:
    playlistType = 'audio'

    def __init__(self, key, title, tracks, smart=False, summary=''):
        self.ratingKey, self.title, self.tracks, self.smart, self.summary = key, title, tracks, smart, summary

    def items(self):
        return list(self.tracks)


class Radio:
    """Every song leads to the same two songs, and to one of its own."""

    def __init__(self, common=(('Nuri Teal', 'Snow'), ('Ko-Lune', 'Lantern'))):
        self.common = common

    def song_radio(self, artist, title):
        return [{'artist': a, 'title': t, 'album': 'Unknown', 'source': 'ytmusic_radio'} for a, t in self.common] + \
            [{'artist': f'Friend of {artist}', 'title': 'Once', 'album': 'X', 'source': 'ytmusic_radio'}]

    def artist_radio(self, artist):
        return []


SONGS = [track(1, 'Sora Vale', 'Low Tide'), track(2, 'Ilo Marsh', 'Harbor'), track(3, 'Sora Vale', 'Quiet')]


@pytest.fixture
def ann(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    import library_review
    monkeypatch.setattr(library_review, 'DATA_DIR', str(tmp_path))
    mine = [Playlist(30, 'Road Trip', SONGS)]
    server = NS(playlists=lambda: mine)
    monkeypatch.setattr(pins, 'everyone', lambda: ['ann'])
    monkeypatch.setattr(pins, 'is_owner', lambda user: True)
    monkeypatch.setattr(pins, 'access_of', lambda user: ('t', 'u'))
    pinned = [30]
    monkeypatch.setattr(pins, 'read_list', lambda *a, **k: [
        {'source': SERVER, 'type': 'playlist', 'ratingKey': str(k), 'title': next((p.title for p in mine if p.ratingKey == k), '?'),
         'smart': False, 'addedAt': k} for k in pinned])
    section = NS(searchTracks=lambda: SONGS)

    def sync(now):
        pins.sync(section, SERVER, now=now)
        pp.look(lambda user: server, now=now)
    return NS(sync=sync, playlists=mine, server=server, section=section, pinned=pinned, folder=tmp_path)


@pytest.mark.parametrize('title, smart, summary, home', [
    ('Road Trip', False, '', ('More like Road Trip', True)),
    ('All Music', True, '', ('More like All Music', True)),
    ('AI: rainy day', False, '', ('AI: rainy day', False)),
    ('Copied one', False, playlist_info.MARK + 'A copy of the playlist you sent', ('Copied one', False)),
    ('You Might Like', False, '', ('You Might Like', False)),
    ('More like Road Trip', False, '', ('More like Road Trip', False)),
    ('Delete', False, '', (None, False)), ('Fix Metadata', False, '', (None, False)),
    ('Manual Fix', False, '', (None, False)), ('Soon to go', False, '', (None, False)),
    ('Are You Sure?', False, '', (None, False))])
def test_where_new_songs_go(title, smart, summary, home):
    assert pp.home_of(title, smart, summary) == home


def test_one_song_a_day_the_first_at_once(ann):
    ann.sync(at(1, 22))
    (user, pin_id), = pp.due(at(1, 22))
    song = {'artist': 'Nuri Teal', 'title': 'Snow'}
    pp.settled(user, pin_id, song, '/music/albums/Nuri Teal/Snow.mp3', now=at(1, 22))
    assert pp.due(at(1, 23)) == [] and pp.due(at(2, 1)) == []        # not twice a day, and not before the hour
    assert pp.due(at(2, pp.PLAYLIST_HOUR)) == [(user, pin_id)]
    pp.settled(user, pin_id, now=at(2, 4))                            # nothing found: tomorrow again
    assert pp.due(at(2, 20)) == [] and len(pp.due(at(3, 4))) == 1
    assert pins.summary('ann')[0]['grown'] == 1 and pins.summary('ann')[0]['last'] == 'Nuri Teal – Snow'


def test_the_song_most_of_the_playlist_leads_to_wins(ann):
    ann.sync(at(1))
    (user, pin_id), = pp.due(at(1))
    today = pp.plan(user, pin_id, ann.server, ann.section, Radio(), now=at(1))
    assert [(s['artist'], s['title'], s['seeds']) for s in today['songs'][:2]] == [('Nuri Teal', 'Snow', 3), ('Ko-Lune', 'Lantern', 3)]
    assert (today['home'], today['separate'], today['after']) == ('More like Road Trip', True, None)


def test_songs_here_versions_and_what_was_turned_down_are_left_out(ann):
    folder = ann.folder / 'ann'
    folder.mkdir()
    db = sqlite3.connect(folder / 'music_ai.db')
    db.execute('CREATE TABLE track_scores (artist, rating, liking, heard)')
    db.execute('CREATE TABLE blacklist (artist, title)')
    db.executemany('INSERT INTO track_scores VALUES (?, ?, ?, ?)', [
        ('Low Act', 2, -1, 1), ('Mixed Act', 2, -1, 1), ('Mixed Act', 8, 0.6, 1), ('Skipped Act', 0, -0.4, 1), ('Skipped Act', 0, -0.2, 1)])
    db.execute("INSERT INTO blacklist VALUES ('Gone Act', 'Gone')")
    db.commit()
    db.close()
    artists, songs = pp.turned_down('Ann')
    assert artists == {taste.artist_key('Low Act'), taste.artist_key('Skipped Act')} and songs == {taste.song_key('Gone Act', 'Gone')}
    radio = Radio((('Low Act', 'A'), ('Skipped Act', 'B'), ('Gone Act', 'Gone'), ('Ilo Marsh', 'Harbor'), ('Ko-Lune', 'Lantern (Live)'),
                   ('Mixed Act', 'C')))
    ann.sync(at(1))
    (user, pin_id), = pp.due(at(1))
    assert pp.plan(user, pin_id, ann.server, ann.section, radio, now=at(1))['songs'][0]['artist'] == 'Mixed Act'


def test_a_song_taken_out_never_comes_back_nor_its_artist(ann):
    ann.sync(at(1))
    (user, pin_id), = pp.due(at(1))
    added = track(9, 'Nuri Teal', 'Snow')
    pp.settled(user, pin_id, {'artist': 'Nuri Teal', 'title': 'Snow'}, playlist_keeper._files(added)[0], now=at(1))
    more = Playlist(31, 'More like Road Trip', [added])
    ann.playlists.append(more)
    pp.plan(user, pin_id, ann.server, ann.section, Radio(), now=at(2))         # seen in there
    more.tracks = []                                                          # and taken out
    for n in range(pp.LAST_ARTISTS):                                          # long past the last artists added
        pp.settled(user, pin_id, {'artist': f'Act {n}', 'title': 'T'}, f'/x/{n}.mp3', now=at(3 + n))
    radio = Radio((('Nuri Teal', 'Another Song'), ('Ko-Lune', 'Lantern')))
    assert pp.plan(user, pin_id, ann.server, ann.section, radio, now=at(9))['songs'][0]['artist'] == 'Ko-Lune'


def test_seeds_are_different_artists_and_none_rated_low():
    tracks = [track(n, f'Act {n % 3}', f'T{n}') for n in range(9)] + [track(99, 'Bad Act', 'No', rating=4)]
    seeds = pp.seeds_of(tracks, random.Random(1))
    assert len(seeds) == pp.SEEDS and len({a for a, _ in seeds[:3]}) == 3 and 'Bad Act' not in {a for a, _ in seeds}


def test_only_a_choice_of_songs_is_kept(ann):
    ann.playlists += [Playlist(40, 'All Music', SONGS, smart=True), Playlist(41, 'You Might Like', SONGS), Playlist(42, 'Delete', SONGS)]
    ann.pinned[:] = [40, 41, 42]
    ann.sync(at(1))
    assert not pins.kept_by()(SONGS[0])
    assert {p['name']: p['note'] for p in pins.summary('ann')}['Delete'].startswith('left alone')
    assert len(pp.due(at(1))) == 2                                             # Delete is never grown
    ann.pinned[:] = [30]
    ann.sync(at(2))
    assert pins.kept_by()(SONGS[0]) and not pins.kept_by()(track(77, 'X', 'Y'))


def test_a_more_like_playlist_pinned_next_to_its_own_grows_once(ann):
    ann.playlists.append(Playlist(31, 'More like Road Trip', []))
    ann.pinned[:] = [30, 31]
    ann.sync(at(1))
    assert pp.due(at(1)) == [('ann', 'playlist:30')]
    ann.pinned[:] = [31]
    ann.sync(at(2))
    assert pp.due(at(2)) == [('ann', 'playlist:31')]


def test_what_musicai_added_is_not_the_listeners_choice(ann):
    ann.sync(at(1))
    pp.settled('ann', 'playlist:30', {'artist': 'Nuri Teal', 'title': 'Snow'}, '/music/a.mp3', now=at(1))
    assert pp.added_files('ANN') == {'/music/a.mp3'} and pp.added_files('ben') == set()
    playlists = [Playlist(1, 'More like Road Trip', [track(5, 'A', 'B')]), Playlist(2, 'Mine', [track(6, 'A', 'C')])]
    assert taste.own_playlist_songs(NS(playlists=lambda: playlists)) == {'6'}
    assert 'Road Trip' in playlist_info.text_for('More like Road Trip')


# -- the background run ----------------------------------------------------------------

@pytest.fixture
def bot(ann, monkeypatch):
    import discord_bot
    import library_state
    monkeypatch.setattr(discord_bot, 'CYCLE_RUNNING', False)
    monkeypatch.setattr(discord_bot, '_any_cycle_running_file', lambda: False)
    monkeypatch.setattr(discord_bot, '_ARL_STALE_FLAG', '/nonexistent/flag')
    monkeypatch.setattr(pins, 'room_left', lambda folder: True)
    monkeypatch.setattr(discord_bot, '_pinned_playlist_plan',
                        lambda user, pin_id: pp.plan(user, pin_id, ann.server, ann.section, Radio()))
    marked, placed = [], []
    monkeypatch.setattr(library_state, 'mark', lambda path, state: marked.append((path, state)))
    monkeypatch.setattr(playlist_keeper, '_add_places', placed.extend)
    ann.sync(None)
    return NS(module=discord_bot, marked=marked, placed=placed)


def test_a_night_brings_one_song_the_next_idea_when_one_fails(bot, monkeypatch):
    asked = []

    async def download(user, artist, title, album, url, source, request_context=None, discord_user=None, pick=False):
        asked.append((artist, pick))
        return (False, 'queue', {'success': False}) if artist == 'Nuri Teal' else (True, 'immediate', {'file_path': f'/music/{title}.mp3'})
    monkeypatch.setattr(bot.module, 'try_immediate_download', download)
    asyncio.run(bot.module._grow_pinned_playlists())
    asyncio.run(bot.module._grow_pinned_playlists())
    assert asked == [('Nuri Teal', True), ('Ko-Lune', True)]
    assert bot.marked == [('/music/Lantern.mp3', 'probation')]
    (place,) = bot.placed
    assert (place['user'], place['playlist'], place['path'], place['create']) == ('ann', 'More like Road Trip', '/music/Lantern.mp3', True)
    text = bot.module._pins_embed('ann').description
    assert 'one new song a night in **More like Road Trip**' in text and 'Ko-Lune – Lantern' in text


def test_a_busy_downloader_costs_no_turn(bot, monkeypatch):
    async def busy(*a, **k):
        return False, 'lock_timeout', None
    monkeypatch.setattr(bot.module, 'try_immediate_download', busy)
    asyncio.run(bot.module._grow_pinned_playlists())
    assert pp.due() == [('ann', 'playlist:30')] and bot.placed == []
