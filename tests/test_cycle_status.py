"""The download-cycle status message: each user's cycle keeps its own record
files, and the bot draws the pinned status message (with the playlist guide
above it) from them."""
import asyncio
import json
import os
import socket
from datetime import datetime, timedelta, timezone

import pytest

import cycle_schedule
import cycle_status
import discord_bot


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setattr(discord_bot, 'DATA_DIR', str(tmp_path))
    monkeypatch.setattr(discord_bot, '_ARL_STALE_FLAG', str(tmp_path / 'arl_stale.flag'))
    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING', {'alice_d': 'alice', 'bob_d': 'bob', 'carol_d': 'carol'})
    monkeypatch.setattr(discord_bot, '_PENDING_ERROR_MESSAGES', [])
    monkeypatch.setattr(discord_bot, '_CYCLE_STATUS_MESSAGE', None)
    monkeypatch.setattr(discord_bot, '_PLAYLIST_GUIDE_MESSAGE', None)
    monkeypatch.setattr(discord_bot, '_status_drawn', None)
    monkeypatch.setattr(discord_bot, '_STATUS_LOCK', asyncio.Lock())
    monkeypatch.setattr(discord_bot, '_library_numbers', None)
    monkeypatch.setattr(discord_bot, '_library_counted_at', 0.0)
    monkeypatch.setattr(discord_bot, '_library_count_task', None)
    monkeypatch.setattr(discord_bot.arl_auto, 'enabled', lambda: True)
    return tmp_path


def finished_night(hours_ago=2.0, took_minutes=60, checks=None):
    end = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    cycle_schedule.save({
        'next_check': (end + timedelta(days=1)).isoformat(), 'hour': 5,
        'night': {'started': (end - timedelta(minutes=took_minutes)).isoformat(), 'finished': end.isoformat(),
                  'due': [n for n, c in (checks or {}).items() if c.get('run')], 'done': []},
        'users': {n: dict(c, checked=(end - timedelta(minutes=took_minutes)).isoformat())
                  for n, c in (checks or {}).items()}})


def text_of(embed):
    return '\n'.join([embed.title or '', embed.description or '']
                     + [f"{f.name}\n{f.value}" for f in embed.fields])


def field(embed, start):
    return next(f for f in embed.fields if f.name.startswith(start) or start in f.name)


# -- the record files ------------------------------------------------------------

def test_each_users_result_is_kept_whatever_order_the_cycles_finish_in(data):
    start = datetime.now(timezone.utc) - timedelta(minutes=30)
    cycle_status.write_running('alice', start, ['Music'])
    cycle_status.update_running('alice', 'Trending', 'Downloading charts', 4)
    cycle_status.write_complete('bob', start, {'trending': 3, 'similar_tracks': 5}, {'songs': 900})
    cycle_status.write_skipped('carol', 'No Plex listening activity in the last 30 days')

    records = cycle_status.records(str(data))
    assert records['alice']['state'] == cycle_status.RUNNING
    assert records['alice']['phase'] == 'Trending' and records['alice']['downloaded'] == 4
    assert records['bob']['state'] == cycle_status.COMPLETE and records['bob']['total_downloaded'] == 8
    assert records['carol']['state'] == cycle_status.SKIPPED

    cycle_status.write_complete('alice', start, {'album_completion': 2})
    cycle_status.remove_running('alice')
    records = cycle_status.records(str(data))
    assert {u: r['state'] for u, r in records.items()} == {
        'alice': 'complete', 'bob': 'complete', 'carol': 'skipped'}
    assert cycle_status.running_users(str(data)) == []


def test_the_newest_of_a_users_records_is_their_last_result(data):
    cycle_status.write_complete('alice', None, {'trending': 1})
    later = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    path = cycle_status.path(cycle_status.SKIPPED, 'alice', str(data))
    with open(path, 'w') as fh:
        json.dump({'user': 'alice', 'reason': 'quiet month', 'timestamp': later}, fh)
    assert cycle_status.records(str(data))['alice']['state'] == cycle_status.SKIPPED


def test_a_cycle_whose_process_is_gone_shows_as_stopped_and_blocks_nothing(data):
    cycle_status.write_running('alice', datetime.now(timezone.utc), ['Music'])
    path = cycle_status.path(cycle_status.RUNNING, 'alice', str(data))
    with open(path) as fh:
        record = json.load(fh)
    record.update(pid=2 ** 22 + 12345, host=socket.gethostname())     # no such process
    with open(path, 'w') as fh:
        json.dump(record, fh)
    assert cycle_status.records(str(data))['alice']['state'] == cycle_status.STOPPED
    assert discord_bot._any_cycle_running_file() is False

    record['host'] = 'another-host'          # can't be checked from here: still running
    with open(path, 'w') as fh:
        json.dump(record, fh)
    assert discord_bot._any_cycle_running_file() is True


def test_a_cycle_reports_its_stage_and_songs_so_far_through_its_own_file(data, monkeypatch):
    import app
    monkeypatch.setattr(app, 'PLEX_USERNAME', 'alice')
    stats = app._new_cycle_stats(datetime.now())
    monkeypatch.setattr(app, '_CYCLE_STATS', stats)
    app._write_cycle_running_file(datetime.now())
    stats['downloads']['trending'] = 6
    app._push_cycle_status('Top artists', 'Fetching top-artist songs')
    record = cycle_status.records(str(data))['alice']
    assert (record['phase'], record['downloaded']) == ('Top artists', 6)

    stats['library_stats'] = {'songs': 1200, 'probation': 40, 'soon_to_go': 3}
    app._write_cycle_complete_file(stats, error='Plex went away')
    app._remove_cycle_running_file()
    record = cycle_status.records(str(data))['alice']
    assert record['state'] == cycle_status.COMPLETE and record['error'] == 'Plex went away'
    assert record['total_downloaded'] == 6 and record['library']['songs'] == 1200


# -- the status message --------------------------------------------------------------

def test_after_a_night_everyone_shows_their_songs_and_what_the_check_said(data):
    finished_night(checks={
        'alice': {'run': True, 'reason': 'busy lately (30 plays in the last 3 days, usually 12); 64 plays since the last cycle'},
        'bob': {'run': True, 'reason': 'busy lately'},
        'carol': {'run': False, 'reason': '12 of 40 plays since the last cycle'}})
    now = datetime.now(timezone.utc)
    cycle_status.write_complete('alice', now - timedelta(hours=3),
                                {'similar_tracks': 6, 'trending': 10, 'user_playlists': 2},
                                {'songs': 12345, 'probation': 210, 'soon_to_go': 15})
    cycle_status.write_complete('bob', now - timedelta(hours=3), {})

    embed = discord_bot._build_cycle_status_embed()
    assert embed.title == '✅ Download cycles'
    assert embed.color == discord_bot.discord.Color.green()
    assert embed.footer.text == 'Music AI | Download Cycle Status'
    assert '🟢 **Deezer** is signed in' in embed.description
    assert 'paused' not in text_of(embed)

    alice = field(embed, '✅ alice')
    assert '**18 new songs**' in alice.value
    assert '🎯 Your taste **6**' in alice.value and '📈 Trending **10**' in alice.value
    assert '🎧 Popular playlists **2**' in alice.value and 'Album completion' not in alice.value
    assert '🎶 Picked for a cycle' in alice.value and '64 plays since the last cycle' in alice.value
    assert 'Nothing new this time' in field(embed, '✅ bob').value
    carol = field(embed, '➖ carol').value
    assert 'No cycle yet' in carol and '💤 Not yet: 12 of 40 plays since the last cycle' in carol

    assert '**12,345** songs' in field(embed, '📚 Library').value
    assert '**210** on probation' in field(embed, '📚 Library').value
    nxt = field(embed, '🗓️ Next check').value
    assert 'quietest hour' in nxt and 'listened a lot lately' in nxt
    assert not any('Tonight' in f.name for f in embed.fields)


def test_a_listener_never_checked_shows_no_cycle_yet(data):
    finished_night(hours_ago=0)
    cycle_status.write_complete('alice', None, {'trending': 4})
    bob = field(discord_bot._build_cycle_status_embed(), '➖ bob').value
    assert bob == 'No cycle yet'


def test_the_library_is_counted_live_in_a_worker_thread(data, tmp_path, monkeypatch):
    import library_state
    albums = tmp_path / 'albums' / 'Artist' / 'Album'
    albums.mkdir(parents=True)
    for name in ('01 One.flac', '02 Two.mp3', 'cover.jpg'):
        (albums / name).write_bytes(b'x')
    monkeypatch.setattr(library_state, 'LIBRARY_ROOT', str(tmp_path / 'albums'))
    monkeypatch.setattr(library_state, 'counts', lambda: {library_state.PROBATION: 1, library_state.SOON_TO_GO: 0})

    async def run():
        discord_bot._recount_library_if_due()
        await discord_bot._library_count_task
        discord_bot._recount_library_if_due()          # counted already this hour
        assert discord_bot._library_count_task.done()
    asyncio.run(run())
    library = field(discord_bot._build_cycle_status_embed(), '📚 Library').value
    assert '**2** songs' in library and '**1** on probation' in library


def test_during_the_night_the_running_cycle_shows_its_stage_and_the_due_ones_wait(data):
    cycle_schedule.begin_night(['alice', 'bob'])
    cycle_status.write_running('alice', datetime.now(timezone.utc), ['Music'])
    cycle_status.update_running('alice', 'Trending', 'Downloading trending music', 4)
    old = cycle_status.path(cycle_status.COMPLETE, 'bob', str(data))
    cycle_status.write_complete('bob', None, {'trending': 7})
    record = json.load(open(old))
    record['end_time'] = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    json.dump(record, open(old, 'w'))

    embed = discord_bot._build_cycle_status_embed()
    assert embed.title == '⏳ Download cycle in progress'
    running = field(embed, '⏳ alice').value
    assert '**Trending** · Downloading trending music' in running and '**4 new songs** so far' in running
    bob = field(embed, '🕒 bob').value
    assert 'Waiting for its turn tonight' in bob and 'Last cycle: 7 new songs' in bob
    assert 'No cycle yet' in field(embed, '➖ carol').value          # not due tonight
    assert '**2** listeners still to go' in field(embed, '🌙 Tonight').value
    assert not any(f.name.startswith('🗓️') for f in embed.fields)
    # Running listeners come first.
    assert embed.fields[0].name.startswith('⏳')

    cycle_schedule.mark_cycle('bob')
    cycle_status.remove_running('alice')
    cycle_status.write_complete('alice', None, {'trending': 4})
    cycle_schedule.mark_cycle('alice')
    cycle_schedule.finish_night()
    assert not discord_bot._cycle_view()['in_progress']


def test_deezer_paused_line_names_who_is_renewing_the_sign_in(data, monkeypatch):
    open(discord_bot._ARL_STALE_FLAG, 'w').close()
    assert 'the local AI is signing in again' in discord_bot._build_cycle_status_embed().description
    monkeypatch.setattr(discord_bot.arl_auto, 'enabled', lambda: False)
    assert 'the admin has been asked' in discord_bot._build_cycle_status_embed().description


def test_recent_errors_get_their_own_field(data):
    discord_bot._PENDING_ERROR_MESSAGES.append(('Billboard chart could not be read', None))
    assert 'Billboard chart' in field(discord_bot._build_cycle_status_embed(), '⚠️ Recent errors').value


def test_the_guide_says_in_short_how_to_get_music(data, monkeypatch):
    monkeypatch.delenv('DISCORD_GUIDE_NOTE', raising=False)
    guide = discord_bot._build_playlist_guide_embed()
    text = text_of(guide)
    assert guide.footer.text == 'Music AI | Playlist Guide'
    for needle in ('paste its link', 'Spotify', 'YouTube', '/ai_playlist', 'your own thread', 'Fix Metadata'):
        assert needle in text, needle
    assert len(text) < 500


def test_the_guide_ends_with_the_configured_note(data, monkeypatch):
    monkeypatch.setenv('DISCORD_GUIDE_NOTE', 'The full guide is in your direct messages.')
    assert discord_bot._build_playlist_guide_embed().description.endswith('The full guide is in your direct messages.')


# -- keeping the pair pinned at the bottom of the channel -------------------------

class Msg:
    ids = [100]

    def __init__(self, channel, embed=None, mid=None):
        if mid is None:
            Msg.ids[0] += 1
            mid = Msg.ids[0]
        self.id, self.channel, self.embeds = mid, channel, [embed] if embed is not None else []
        self.pinned, self.deleted = False, False

    async def edit(self, embed=None):
        # Like discord.py: the edit returns a new message; this object keeps the old embed.
        channel = self.channel
        channel.edits += 1
        new = Msg(channel, embed, mid=self.id)
        new.pinned = self.pinned
        channel.messages[channel.messages.index(self)] = new
        return new

    async def pin(self, reason=None):
        self.pinned = True

    async def unpin(self, reason=None):
        self.pinned = False

    async def delete(self):
        self.deleted = True
        if self in self.channel.messages:
            self.channel.messages.remove(self)


class Channel:
    def __init__(self):
        self.messages, self.sent, self.edits = [], [], 0      # newest first

    async def history(self, limit=25):
        for message in list(self.messages[:limit]):
            yield message

    async def send(self, embed=None, **kwargs):
        message = Msg(self, embed)
        self.messages.insert(0, message)
        self.sent.append(message)
        return message

    def shown(self):
        return [(m.embeds[0].footer.text if m.embeds else 'other') for m in self.messages]


@pytest.fixture
def channel(data, monkeypatch):
    chan = Channel()

    async def requests_channel():
        return chan
    monkeypatch.setattr(discord_bot, '_requests_channel', requests_channel)
    finished_night()
    return chan


def refresh():
    asyncio.run(discord_bot._refresh_cycle_status())


def test_first_drawing_posts_the_guide_then_the_status_both_pinned(channel):
    refresh()
    assert channel.shown() == ['Music AI | Download Cycle Status', 'Music AI | Playlist Guide']
    assert all(m.pinned for m in channel.messages)
    refresh()                                  # nothing changed: nothing touched
    assert len(channel.sent) == 2 and channel.edits == 0


def test_the_paused_line_goes_once_deezer_is_signed_in_again(channel):
    refresh()
    open(discord_bot._ARL_STALE_FLAG, 'w').close()
    refresh()
    assert 'paused' in channel.messages[0].embeds[0].description
    os.remove(discord_bot._ARL_STALE_FLAG)
    refresh()
    assert 'paused' not in channel.messages[0].embeds[0].description
    assert '🟢 **Deezer** is signed in' in channel.messages[0].embeds[0].description
    assert len(channel.sent) == 2 and channel.edits == 2


def test_a_restart_edits_the_pair_in_place_even_with_a_post_below_it(channel, monkeypatch):
    refresh()
    channel.messages.insert(0, Msg(channel))           # an AI playlist posted for everyone
    open(discord_bot._ARL_STALE_FLAG, 'w').close()
    monkeypatch.setattr(discord_bot, '_CYCLE_STATUS_MESSAGE', None)
    monkeypatch.setattr(discord_bot, '_PLAYLIST_GUIDE_MESSAGE', None)
    monkeypatch.setattr(discord_bot, '_status_drawn', None)
    refresh()
    assert len(channel.sent) == 2 and channel.edits == 1
    assert channel.shown()[0] == 'other'


def test_a_cycle_starting_moves_the_pair_below_newer_posts(channel):
    refresh()
    channel.messages.insert(0, Msg(channel))
    cycle_schedule.begin_night(['alice'])
    cycle_status.write_running('alice', datetime.now(timezone.utc), ['Music'])
    refresh()
    assert channel.shown() == ['Music AI | Download Cycle Status', 'Music AI | Playlist Guide', 'other']
    assert len(channel.sent) == 4 and all(m.pinned for m in channel.messages[:2])

    # A new stage is not a move: it is edited where it is.
    channel.messages.insert(0, Msg(channel))
    cycle_status.update_running('alice', 'Trending', 'Downloading trending music', 3)
    refresh()
    assert len(channel.sent) == 4 and channel.shown()[0] == 'other'
    assert 'Downloading trending music' in channel.messages[1].embeds[0].fields[0].value


def test_a_missing_guide_brings_the_pair_back_together(channel):
    refresh()
    guide = channel.messages[1]
    asyncio.run(guide.delete())
    discord_bot._PLAYLIST_GUIDE_MESSAGE = None
    discord_bot._status_drawn = None
    refresh()
    assert channel.shown() == ['Music AI | Download Cycle Status', 'Music AI | Playlist Guide']
    assert len(channel.sent) == 4
