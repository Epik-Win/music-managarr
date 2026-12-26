"""Followed Spotify playlists: every song downloaded, taken as rated 4★, no Plex playlist."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import followed_playlists as fp
import taste

LINK = 'https://open.spotify.com/playlist/AbCdEfGhIjKlMnOpQrStUv?si=abc'
PID = 'AbCdEfGhIjKlMnOpQrStUv'
SONGS = [{'artist': 'Sora Vale', 'title': 'Harbor', 'album': 'Tides'}, {'artist': 'Ilo Marsh', 'title': 'Lantern'}]


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    return tmp_path


def test_only_spotify_playlist_links_have_an_id():
    assert fp.playlist_id(LINK) == PID == fp.playlist_id(f'spotify:playlist:{PID}')
    assert fp.playlist_id(f'https://open.spotify.com/intl-fr/playlist/{PID}') == PID
    assert fp.playlist_id('https://open.spotify.com/album/1A2B3C4D5E6F7G8H9I0J1K') is None
    assert fp.playlist_id('https://youtu.be/x') is None


def test_following_brings_every_song_once_and_new_ones_later():
    assert fp.follow(7, 'ann', 70, LINK, 'Road Trip', SONGS) == (False, 2)
    assert fp.follow(7, 'ann', 70, LINK, 'Road Trip', SONGS) == (True, 0)
    assert fp.refreshed('7', PID, 'Road Trip!', SONGS + [{'artist': 'Nuri Teal', 'title': 'Snow'}]) == 1
    assert [s['title'] for *_rest, s in fp.waiting()] == ['Harbor', 'Lantern', 'Snow']
    assert fp.summary(7)[0]['name'] == 'Road Trip!' and fp.summary(7)[0]['waiting'] == 3
    fp.refreshed(7, PID, None, None)                                   # private now: kept, marked
    assert fp.summary(7)[0]['readable'] is False and fp.summary(7)[0]['waiting'] == 3


def test_a_download_is_kept_and_a_song_never_found_is_given_up(tmp_path):
    fp.follow(7, 'ann', 70, LINK, 'Road Trip', SONGS)
    keys = {s['title']: k for _u, _p, _i, k, s in fp.waiting()}
    fp.settled(7, PID, keys['Harbor'], True, str(tmp_path / 'a' / 'Harbor.mp3'))
    for _ in range(fp.MAX_TRIES):
        fp.settled(7, PID, keys['Lantern'], False)
    row = fp.summary(7)[0]
    assert (row['done'], row['waiting'], row['failed']) == (1, 0, 1)
    assert fp.files_of('ANN') == {str(tmp_path / 'a' / 'Harbor.mp3')} and fp.files_of('bob') == set()


def test_unfollowing_keeps_the_songs_and_says_what_was_stopped():
    fp.follow(7, 'ann', 70, LINK, 'Road Trip', SONGS)
    assert fp.unfollow(7, PID) == 'Road Trip' and fp.unfollow(7, PID) is None and fp.summary(7) == []


def test_a_followed_song_is_liked_as_a_4_star_one_until_skipped_more_than_played():
    song = taste.Song(key='1', artist='A', title='T')
    assert taste.liking(0, song, taste.Signals(followed=True)) == taste.FOLLOWED_LIKING >= taste.LOVED
    skipped = taste.Song(key='1', artist='A', title='T', plays=1, skips=4)
    assert taste.liking(1, skipped, taste.Signals(followed=True)) < 0
    p = taste.build('ann', [taste.Song(key='1', artist='A', title='T', path='/m/a.mp3'),
                            taste.Song(key='2', artist='A', title='U', path='/m/b.mp3')], followed={'/m/a.mp3'})
    assert p.songs['1'] == taste.FOLLOWED_LIKING and p.songs['2'] == 0 and '1' in p.heard


@pytest.fixture
def bot(monkeypatch):
    import discord_bot
    monkeypatch.setattr(discord_bot, 'CYCLE_RUNNING', False)
    monkeypatch.setattr(discord_bot, '_any_cycle_running_file', lambda: False)
    monkeypatch.setattr(discord_bot, '_ARL_STALE_FLAG', '/nonexistent/flag')
    shown, refreshed, made = [], [], []

    async def show(user_id, move=True):
        shown.append((str(user_id), move))

    async def refresh(plex_user):
        refreshed.append(plex_user)
    monkeypatch.setattr(discord_bot, '_show_follows', show)
    monkeypatch.setattr(discord_bot, 'refresh_plex_library', refresh)
    monkeypatch.setattr(discord_bot, 'make_request_playlist', lambda *a, **k: made.append(a))
    return SimpleNamespace(module=discord_bot, shown=shown, refreshed=refreshed, made=made)


def test_the_background_run_downloads_what_waits_and_makes_no_playlist(bot, monkeypatch, tmp_path):
    fp.follow(7, 'ann', 70, LINK, 'Road Trip', SONGS)
    asked = []

    async def download(plex_user, artist, title, album, url, source, request_context=None, discord_user=None):
        asked.append((plex_user, artist, title, source))
        return True, 'immediate', {'file_path': str(tmp_path / f'{title}.mp3')}
    monkeypatch.setattr(bot.module, 'try_immediate_download', download)
    asyncio.run(bot.module._follow_once())
    assert asked == [('ann', 'Sora Vale', 'Harbor', 'spotify_followed'), ('ann', 'Ilo Marsh', 'Lantern', 'spotify_followed')]
    assert fp.summary(7)[0]['done'] == 2 and len(fp.files_of('ann')) == 2
    assert bot.refreshed == ['ann'] and bot.shown == [('7', False)] and bot.made == []


def test_a_busy_downloader_stops_the_run_without_counting_a_failure(bot, monkeypatch):
    fp.follow(7, 'ann', 70, LINK, 'Road Trip', SONGS)

    async def busy(*a, **k):
        return False, 'queue', None
    monkeypatch.setattr(bot.module, 'try_immediate_download', busy)
    asyncio.run(bot.module._follow_once())
    assert all(s['tries'] == 0 for *_rest, s in fp.waiting()) and len(fp.waiting()) == 2


def test_a_song_that_cannot_be_found_does_not_hold_up_the_next(bot, monkeypatch):
    fp.follow(7, 'ann', 70, LINK, 'Road Trip', SONGS)
    asked = []

    async def download(plex_user, artist, title, *a, **k):
        asked.append(title)
        return False, 'queue', {'success': False, 'error': 'not found'}
    monkeypatch.setattr(bot.module, 'try_immediate_download', download)
    asyncio.run(bot.module._follow_once())
    assert asked == ['Harbor', 'Lantern'] and all(s['tries'] == 1 for *_rest, s in fp.waiting())


def test_a_playlist_due_again_is_read_for_new_songs(bot, monkeypatch):
    fp.follow(7, 'ann', 70, LINK, 'Road Trip', SONGS)
    monkeypatch.setattr(fp, 'CHECK_HOURS', 0)

    async def read(link):
        return {'type': 'playlist', 'name': 'Road Trip', 'tracks': SONGS + [{'artist': 'Nuri Teal', 'title': 'Snow'}]}

    async def busy(*a, **k):
        return False, 'queue', None
    monkeypatch.setattr(bot.module, '_read_spotify_playlist', read)
    monkeypatch.setattr(bot.module, 'try_immediate_download', busy)
    asyncio.run(bot.module._follow_once())
    assert fp.summary(7)[0]['waiting'] == 3


def test_the_list_says_what_is_followed_and_how_to_stop(bot):
    fp.follow(7, 'ann', 70, LINK, 'Road Trip', SONGS)
    embed = bot.module._follow_embed(7)
    assert embed.title == bot.module.FOLLOW_TITLE and 'Road Trip' in embed.description and '2 to go' in embed.description
    assert '/unfollow_playlist' in embed.footer.text and 'No Plex playlist' in embed.footer.text
    assert bot.module._follow_embed(8) is None


def test_a_new_message_in_the_thread_moves_the_list_down_once(bot, monkeypatch):
    import discord
    fp.follow(7, 'ann', 70, LINK, 'Road Trip', SONGS)
    moved = []

    async def later(user_id, delay=10.0):
        moved.append(user_id)
    monkeypatch.setattr(bot.module, '_move_follows_later', later)

    class Thread(discord.Thread):
        def __init__(self):
            self.id = 70
    message = lambda author, embeds=(): SimpleNamespace(channel=Thread(), type=discord.MessageType.default,
                                                        author=SimpleNamespace(id=author), embeds=list(embeds))

    async def run():
        await bot.module._keep_follows_last(message(5))
        await bot.module._keep_follows_last(message(6))          # a burst: the earlier move is called off
        await asyncio.sleep(0)
    asyncio.run(run())
    assert moved == ['7']
