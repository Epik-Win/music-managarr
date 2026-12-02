"""The request history says what really happened, and the bot and a cycle, in
separate processes, don't undo each other: a song that downloaded is not left
"pending", where a failed request would look the same as a finished one."""
import asyncio
import json
from types import SimpleNamespace

import pytest

import discord_bot


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "discord_requests.json"
    monkeypatch.setattr(discord_bot, "REQUESTS_DB", str(path))
    monkeypatch.setattr(discord_bot, "REQUEST_HISTORY", {})
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    return path


def _saved(db, user="u"):
    return json.loads(db.read_text())[user]


@pytest.mark.parametrize("mode, result, status, text", [
    ("immediate", {"file_path": "/music/a.mp3"}, "completed", "Downloaded: /music/a.mp3"),
    ("existing", {"file_path": "/music/a.mp3"}, "completed", "Already in the library: /music/a.mp3"),
    ("queue", {"error": "All tools failed"}, "pending", "All tools failed"),       # the next cycle retries it
    ("queue", None, "pending", "Queued"),
    ("lock_timeout", None, "pending", "Queued")])
def test_the_outcome_of_the_bots_attempt_is_recorded(db, mode, result, status, text):
    entry = discord_bot.track_request("u", "A", "One", "music_request_youtube")
    discord_bot.record_request_outcome("u", entry, mode, result)
    [saved] = _saved(db)
    assert saved["status"] == status and text in saved["result"]


def test_only_that_request_changes(db):
    first = discord_bot.track_request("u", "A", "One", "music_request_youtube")
    discord_bot.track_request("u", "B", "Two", "music_request_youtube")
    discord_bot.record_request_outcome("u", first, "immediate", {"file_path": "/x.mp3"})
    assert [r["status"] for r in _saved(db)] == ["completed", "pending"]


def test_a_new_request_keeps_what_a_cycle_saved(db):
    discord_bot.track_request("u", "A", "One", "music_request_youtube")
    history = json.loads(db.read_text())                     # a cycle, in its own process
    history["u"][0]["status"] = "completed"
    db.write_text(json.dumps(history))
    discord_bot.track_request("u", "B", "Two", "music_request_youtube")
    assert [(r["title"], r["status"]) for r in _saved(db)] == [("One", "completed"), ("Two", "pending")]
    assert [r["status"] for r in discord_bot.get_recent_requests("u")] == ["completed", "pending"]


def test_a_cycle_keeps_a_request_added_while_it_worked(db, monkeypatch):
    import app
    discord_bot.track_request("u", "A", "One", "music_request_youtube")
    monkeypatch.setattr(app, "check_if_track_exists", lambda *a, **k: (False, None, None))
    analyzer = object.__new__(app.MusicAIAnalyzer)

    def download(recs, **kwargs):
        discord_bot.track_request("u", "B", "Arrived meanwhile", "music_request_youtube")
        return recs

    analyzer.download_recommended_music = download
    assert analyzer.process_discord_requests() == 1
    assert [(r["title"], r["status"]) for r in _saved(db)] == [("One", "completed"), ("Arrived meanwhile", "pending")]


def test_a_cycle_leaves_requests_it_did_not_handle_alone(db, monkeypatch):
    import app
    done = discord_bot.track_request("u", "A", "Settled", "music_request_youtube")
    discord_bot.record_request_outcome("u", done, "immediate", {"file_path": "/x.mp3"})
    discord_bot.track_request("u", "B", "Waiting", "music_request_youtube")
    monkeypatch.setattr(app, "check_if_track_exists", lambda *a, **k: (False, None, None))
    analyzer = object.__new__(app.MusicAIAnalyzer)
    analyzer.download_recommended_music = lambda recs, **kwargs: []
    assert analyzer.process_discord_requests() == 1
    settled, waiting = _saved(db)
    assert settled["result"] == "Downloaded: /x.mp3" and waiting["status"] == "failed"


def test_a_damaged_file_is_not_saved_over(db):
    db.write_text("{not json")
    entry = discord_bot.track_request("u", "A", "One", "music_request_youtube")
    discord_bot.record_request_outcome("u", entry, "immediate", {"file_path": "/x.mp3"})
    assert db.read_text() == "{not json"


SUW_LINK = "https://youtube.com/source/vid00000001/shorts?si=abc"
SUW_METADATA = {
    "type": "track", "artist": "Suw Umodw", "title": "Another Love", "album": "Momjh from Another Love",
    "source": "youtube", "url": "https://www.youtube.com/watch?v=vid00000001", "uploader": "Suw Umodw",
    "video_title": "Another Love", "description": "Provided to YouTube by ITNO/Columbia Another Love · Suw Umodw"}


def _request_a_song(db, monkeypatch, tmp_path, answer):
    """A link goes through the real request handler, its history and its final
    message; only reading the link and the download itself are stand-ins."""
    calls, replies = [], []

    class Status:
        async def edit(self, content=None, embed=None):
            replies.append(embed)

    class Private:
        async def reply(self, text=None, embed=None, **kwargs):
            replies.append(embed or text)
            return Status()

        send = reply

    class Lock:
        async def async_acquire(self, timeout=30):
            return True

        def release(self):
            pass

    class Fake:
        def download_track(self, *args):
            calls.append(args)
            return answer

    async def read_link(url, text=""):
        return dict(SUW_METADATA)

    async def no_scan(user):
        pass

    (tmp_path / "albums").mkdir(exist_ok=True)
    monkeypatch.setattr(discord_bot, "extract_link_metadata", read_link)
    monkeypatch.setattr(discord_bot, "refresh_plex_library", no_scan)
    monkeypatch.setattr(discord_bot, "get_downloader_lock", lambda: Lock())
    monkeypatch.setattr(discord_bot, "get_downloader", lambda: Fake())
    monkeypatch.setattr(discord_bot, "get_user_library", lambda user: str(tmp_path))
    monkeypatch.setattr(discord_bot, "DISCORD_TO_PLEX_MAPPING", {"me": "u"})
    monkeypatch.setattr(discord_bot, "CYCLE_RUNNING", False)
    monkeypatch.setattr(discord_bot, "_any_cycle_running_file", lambda: False)
    author = SimpleNamespace(id=7, mention="<@7>", bot=False, display_name="me", name="me")
    shim = discord_bot._RequestShim(author, SimpleNamespace(id=1), object(), SUW_LINK, 5)
    asyncio.run(discord_bot._handle_request(shim, Private(), requested=True))
    return calls, replies


def test_a_request_that_downloads_ends_completed(db, monkeypatch, tmp_path):
    calls, replies = _request_a_song(db, monkeypatch, tmp_path, {
        "success": True, "file_path": "/music/albums/Suw Umodw/Another Love.mp3", "download_tool": "yt-dlp",
        "metadata": {"artist": "Suw Umodw", "title": "Another Love", "source": "deezer"}})
    assert calls[0][:2] == ("Suw Umodw", "Another Love")
    [saved] = _saved(db)
    assert saved["status"] == "completed" and saved["result"] == "Downloaded: /music/albums/Suw Umodw/Another Love.mp3"
    assert any(f.name == "✅ Status" for f in replies[-1].fields)


def test_a_song_already_there_is_reported_so(db, monkeypatch, tmp_path):
    _calls, replies = _request_a_song(db, monkeypatch, tmp_path, {
        "success": True, "file_path": "/music/albums/Suw Umodw/Another Love.mp3", "download_tool": "none",
        "metadata": {"artist": "Suw Umodw", "title": "Another Love", "source": "existing"}})
    [saved] = _saved(db)
    assert saved["status"] == "completed" and saved["result"].startswith("Already in the library")
    assert any("already exists" in f.value for f in replies[-1].fields)


def test_a_failed_download_says_so_and_stays_queued_with_the_reason(db, monkeypatch, tmp_path):
    _calls, replies = _request_a_song(db, monkeypatch, tmp_path, {"success": False, "error": "All tools failed"})
    [saved] = _saved(db)
    assert saved["status"] == "pending" and "All tools failed" in saved["result"]
    assert any(f.value == "All tools failed" for f in replies[-1].fields)


def test_every_song_of_a_playlist_request_is_recorded_as_requested(db):
    tracks = [{'artist': 'A Band', 'title': 'First Song', 'album': 'Their Album'},
              {'artist': 'A Band', 'title': 'Second Song'}, {'artist': 'A Band', 'title': ''}]
    downloaded = [{'artist': 'A Band', 'title': 'First Song', 'file': '/music/albums/A Band/Their Album/First Song.mp3'}]
    assert discord_bot.record_playlist_request('ann', 'Road Trip', 'https://example.com/p', tracks, downloaded,
                                               discord_user='ann_d') == 2
    saved = json.loads(db.read_text())['ann']
    assert [(e['title'], e['status'], e['result']) for e in saved] == [
        ('First Song', 'completed', 'Downloaded: /music/albums/A Band/Their Album/First Song.mp3'),
        ('Second Song', 'requested', '')]
    assert all(e['type'] == 'music_request_playlist_track' and e['playlist'] == 'Road Trip' for e in saved)


def test_ai_playlists_are_for_everyone_only_in_the_requests_channel_itself(monkeypatch):
    monkeypatch.setattr(discord_bot, 'DISCORD_MAIN_CHANNEL', 100)
    in_channel = SimpleNamespace(channel=SimpleNamespace(id=100))
    in_thread = SimpleNamespace(channel=discord_bot.discord.Thread.__new__(discord_bot.discord.Thread))
    elsewhere = SimpleNamespace(channel=SimpleNamespace(id=7))
    assert discord_bot._ai_playlist_for_everyone(in_channel)
    assert not discord_bot._ai_playlist_for_everyone(in_thread)
    assert not discord_bot._ai_playlist_for_everyone(elsewhere)


def test_a_request_sent_while_deezers_login_is_expired_is_kept_and_taken_up_once_renewed(tmp_path, monkeypatch):
    monkeypatch.setattr(discord_bot, "_ARL_HELD_FILE", str(tmp_path / "held.json"))
    flag = tmp_path / "arl_stale.flag"
    flag.write_text("")
    monkeypatch.setattr(discord_bot, "_ARL_STALE_FLAG", str(flag))
    monkeypatch.setattr(discord_bot, "CYCLE_RUNNING", False)
    monkeypatch.setattr(discord_bot, "_any_cycle_running_file", lambda: False)
    said, handled = [], []

    class Thread:
        id = 77

        async def send(self, content=None, **kwargs):
            said.append(content)

    thread = Thread()
    author = SimpleNamespace(id=5, name="ann", display_name="Ann")
    guild = SimpleNamespace(id=9, get_member=lambda i: author if i == 5 else None)
    message = discord_bot._RequestShim(author, thread, guild, "https://example.com/song", 1234)
    asyncio.run(discord_bot._handle_request(message, discord_bot._ThreadReply(thread), requested=True))
    assert "saved" in said[-1] and "No need to send it again" in said[-1]
    assert json.loads((tmp_path / "held.json").read_text())["requests"][0]["content"] == "https://example.com/song"

    flag.unlink()                                        # the admin renewed the login
    monkeypatch.setattr(discord_bot.bot, "get_guild", lambda i: guild if i == 9 else None)
    monkeypatch.setattr(discord_bot.bot, "get_channel", lambda i: thread if i == 77 else None)

    async def handle(msg, private, requested=False):
        handled.append((msg.author.id, msg.channel.id, msg.content, requested))
    monkeypatch.setattr(discord_bot, "_handle_request", handle)
    assert asyncio.run(discord_bot._resume_held_requests()) == 1
    assert handled == [(5, 77, "https://example.com/song", True)]
    assert "Deezer's login is back" in said[-1]
    assert asyncio.run(discord_bot._resume_held_requests()) == 0     # taken up once
