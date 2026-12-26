"""A playlist that is an album is downloaded as that album.

A YouTube playlist "Zasuh Zexyixq IV: Piano Collection": fourteen videos by a
fan's channel, each named only by its track. Each song is filed under the
album's real artist and album, not the channel and a guess from its title; the
linked videos come before a SoundCloud search (where other people's uploads
share the titles "Spexosia" and "Theme of Mexa Orchestrated"); and
"Ozebukoi" is no copy of "Spexosia".
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

import album_match
import discord_bot
from downloader import Downloader

PLAYLIST = "Zasuh Zexyixq IV: Piano Collection"
VIDEOS = [("vid00000004", "The Srenoji", 218), ("vid00000027", "Theme of Mexa", 232), ("vid00000025", "Spexosia", 190),
          ("vid00000031", "Welcome to Our Town!", 183), ("vid00000029", "Main Theme", 204),
          ("vid00000022", "Mbirawo Mbirawo", 168), ("vid00000028", "Exya the Huzzfokz", 295), ("vid00000024", "Zyyia", 204),
          ("vid00000026", "Melody of Lina", 218), ("vid00000021", "Veybuva, Pwod in the Dark", 5),
          ("vid00000030", "Yduheb Yuuejy", 204), ("vid00000020", "The Battle", 407), ("vid00000005", "Ozebukoi", 434),
          ("vid00000023", "Theme of Mexa Orchestrated", 246)]
ALBUM = [("The Srenoji", 217), ("Theme of Mexa", 238), ("Spexosia", 188), ("Welcome to Our Town!", 187),
         ("Main Theme of Zasuh Zexyixq IV", 203), ("Mbirawo-mbirawo", 172), ("Exya the Huzzfokz", 297), ("Zyyia", 201),
         ("Melody of Lina", 219), ("Veybuva Pwod in the Dark", 216), ("Frooaq Yuuejy", 205), ("The Battle", 409),
         ("Ozebukoi", 440), ("Theme of Mexa (ensemble)", 246)]
FAN_ALBUM = [("The Srenoji", 230), ("Theme of Mexa", 250), ("Spexosia", 200), ("Zyyia", 210), ("Ozebukoi", 300)]


def _songs():
    return [{"artist": "PianoFanChannel", "title": t, "album": "", "duration": d,
             "url": f"https://www.youtube.com/watch?v={v}"} for v, t, d in VIDEOS]


def _deezer(path, **params):
    """Deezer's answers, cut down."""
    albums = {900706651: ("Piano Collections ZASUH ZEXYIXQ IV", "Dofaa Aicixra", ALBUM, 9000000001),
              7001: ("Zasuh Zexyixq IV Piano Collections Special Edition", "fan_upload", FAN_ALBUM, 9100),
              900216431: ("Piano Collections ZASUH ZEXYIXQ IX", "Dofaa Aicixra", [("Otowbem Cuxxehh", 185)], 9200)}
    if path == "search/album":
        return {"data": [{"id": i, "title": a[0], "artist": {"name": a[1]}} for i, a in albums.items()]
                if "zexyixq" in params["q"].lower() else []}
    title, artist, tracks, first = albums[int(path.split("/")[1])]
    return {"id": int(path.split("/")[1]), "title": title, "artist": {"name": artist}, "nb_tracks": len(tracks),
            "tracks": {"data": [{"id": first + 10 * n, "title": f"Piano: {t}", "duration": d}
                                for n, (t, d) in enumerate(tracks)]}}


@pytest.fixture
def deezer(monkeypatch):
    monkeypatch.setattr(album_match, "_get", _deezer)


class TestFindingTheAlbum:
    def test_the_playlist_is_the_released_album(self, deezer):
        found = album_match.find_album(PLAYLIST, _songs())
        assert (found["artist"], found["album"], found["id"]) == ("Dofaa Aicixra", "Piano Collections ZASUH ZEXYIXQ IV",
                                                                  900706651)
        assert found["coverage"] == 1.0
        # Each video is its own track, in order, whatever the titles' spelling.
        assert [found["tracks"][i]["id"] for i in range(14)] == [9000000001 + 10 * n for n in range(14)]
        assert found["tracks"][10]["title"] == "Piano: Frooaq Yuuejy"            # "Yduheb Yuuejy"
        assert found["tracks"][13]["title"] == "Piano: Theme of Mexa (ensemble)"  # same length, 4:06
        assert found["tracks"][9]["title"] == "Piano: Veybuva Pwod in the Dark"   # a 5-second video: a clip

    def test_of_two_albums_holding_the_songs_the_one_named_like_the_playlist(self, monkeypatch):
        # Deezer lists a fan's "Special Edition" with the same fourteen titles first.
        def deezer(path, **params):
            if path == "search/album":
                return {"data": [{"id": 7001, "title": "Zasuh Zexyixq IV Piano Collections Special Edition"},
                                 {"id": 900706651, "title": "Piano Collections ZASUH ZEXYIXQ IV"}]}
            fan = path == "album/7001"
            return {"id": int(path.split("/")[1]), "nb_tracks": 14,
                    "title": "Zasuh Zexyixq IV Piano Collections Special Edition" if fan else "Piano Collections ZASUH ZEXYIXQ IV",
                    "artist": {"name": "fan_upload" if fan else "Dofaa Aicixra"},
                    "tracks": {"data": [{"id": n, "title": t, "duration": d} for n, (t, d) in enumerate(ALBUM)]}}
        monkeypatch.setattr(album_match, "_get", deezer)
        assert album_match.find_album(PLAYLIST, _songs())["artist"] == "Dofaa Aicixra"

    def test_names_in_any_order(self):
        assert album_match.name_alike(PLAYLIST, "Piano Collections ZASUH ZEXYIXQ IV") == 1.0
        assert album_match.name_alike(PLAYLIST, "Piano Collections ZASUH ZEXYIXQ IX") < 1.0

    def test_a_playlist_that_is_no_album(self, deezer):
        assert album_match.find_album("My Mix", _songs()) is None
        mixed = _songs()[:4] + [{"title": f"Other song {n}", "duration": 200} for n in range(6)]
        assert album_match.find_album(PLAYLIST, mixed) is None            # 4 of 10 on the album

    def test_a_same_named_song_of_another_length_is_another_recording(self):
        tracks = [{"id": 1, "title": "Theme of Mexa", "duration": 238}]
        assert album_match.match_tracks([{"title": "Theme of Mexa", "duration": 600}], tracks) == {}
        assert album_match.match_tracks([{"title": "Theme of Mexa", "duration": 0}], tracks)[0]["id"] == 1

    def test_deezer_failing_is_no_album(self, monkeypatch):
        def down(path, **params):
            raise ConnectionError("down")
        monkeypatch.setattr(album_match, "_get", down)
        assert album_match.find_album(PLAYLIST, _songs()) is None


class TestDownloadingIt:
    CONTEXT = "source=youtube_playlist; album=Piano Collections ZASUH ZEXYIXQ IV; " \
              "url=https://www.youtube.com/watch?v=vid00000004; deezer_track=9000000001"

    def test_the_albums_track_is_downloaded_without_a_search(self, tmp_path):
        d = Downloader.__new__(Downloader)
        path = tmp_path / "Piano The Srenoji.mp3"
        asked = []

        def fetch(track_id, target):
            asked.append(track_id)
            path.write_bytes(b"")
            return str(path)

        d.download_deezer_track = fetch
        d._download_with_deemix_timeout = lambda *a, **k: pytest.fail("no search for a known track")
        got = d._try_tool_download("deemix", "Dofaa Aicixra", "Piano: The Srenoji",
                                   "https://www.youtube.com/watch?v=vid00000004", str(tmp_path), self.CONTEXT, None)
        assert asked == ["9000000001"] and got == str(path)

    def test_after_deezer_comes_the_linked_video_then_soundcloud(self):
        d = Downloader.__new__(Downloader)
        tools = d._link_first(["deemix", "soundcloud", "yt-dlp"], "https://www.youtube.com/watch?v=vid00000004",
                              self.CONTEXT)
        assert tools == ["deemix", "yt-dlp", "soundcloud"]

    def test_epilogue_is_not_prologue(self, tmp_path, monkeypatch):
        monkeypatch.delenv("ALBUM_DIR", raising=False)
        d = Downloader.__new__(Downloader)
        d.app_mod = None
        (tmp_path / "Spexosia.mp3").write_bytes(b"")
        d._extract_artist_title_from_file = lambda path: ("Dofaa Aicixra", "Spexosia")
        assert d._find_existing_track("Dofaa Aicixra", "Ozebukoi", str(tmp_path)) is None
        assert d._find_existing_track("Dofaa Aicixra", "Spexosia", str(tmp_path)) == str(tmp_path / "Spexosia.mp3")

    def test_a_releases_version_in_brackets_is_another_recording(self, tmp_path, monkeypatch):
        # The 14th track, "Piano: Theme of Mexa (ensemble)", is not a copy of
        # "Piano: Theme of Mexa", the 2nd.
        monkeypatch.delenv("ALBUM_DIR", raising=False)
        d = Downloader.__new__(Downloader)
        d.app_mod = None
        (tmp_path / "Theme of Mexa.mp3").write_bytes(b"")
        d._extract_artist_title_from_file = lambda path: ("Dofaa Aicixra", "Piano: Theme of Mexa")
        assert d._find_existing_track("Dofaa Aicixra", "Piano: Theme of Mexa (ensemble)", str(tmp_path),
                                      release_title=True) is None
        # A request's title still finds the song whatever its brackets say.
        assert d._find_existing_track("Dofaa Aicixra", "Piano: Theme of Mexa (Official Video)", str(tmp_path))

    def test_a_known_deezer_track_is_checked_as_a_release_title(self, monkeypatch, tmp_path):
        import downloader_manager
        d = Downloader(analyzer=None)
        seen = []
        monkeypatch.setattr(downloader_manager, "is_arl_stale", lambda: False)
        monkeypatch.setattr(d, "_ensure_vpn", lambda: None)
        monkeypatch.setattr(d, "get_metadata_from_sources", lambda *a, **k: None)
        monkeypatch.setattr(d, "_find_existing_track", lambda *a, **k: seen.append(k) or "/music/x.mp3")
        d.download_track("Dofaa Aicixra", "Piano: Theme of Mexa (ensemble)", "Piano Collections ZASUH ZEXYIXQ IV",
                         None, "music_request_youtube_playlist", "u", str(tmp_path), 0, self.CONTEXT)
        d.download_track("Abare", "Hello", None, None, "music_request_youtube", "u", str(tmp_path), 0,
                         "source=youtube")
        assert [k.get("release_title") for k in seen] == [True, False]


def test_the_request_downloads_the_album_tracks_by_their_artist(deezer, monkeypatch, tmp_path):
    """The whole request, through the real handler: only reading the link, the
    download itself and Plex are stand-ins."""
    calls, replies = [], []

    class Status:
        async def edit(self, content=None, embed=None):
            replies.append(embed)

        async def delete(self):
            pass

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
        def download_track(self, artist, title, album, url, kind, user, target, index, context):
            calls.append((artist, title, album, url, kind, context))
            return {"success": True, "file_path": f"/music/albums/{artist}/{album}/{title}.mp3", "download_tool": "deemix",
                    "metadata": {"artist": artist, "title": title, "album": album, "source": "deezer"}}

    async def read_link(url, text=""):
        return {"type": "playlist", "name": PLAYLIST, "tracks": _songs(), "source": "youtube", "url": url}

    async def nothing(*a, **k):
        return None

    async def lidarr(*a):
        pytest.fail("an album Deezer has is not handed to Lidarr")

    (tmp_path / "albums").mkdir()
    monkeypatch.setattr(discord_bot, "REQUESTS_DB", str(tmp_path / "requests.json"))
    monkeypatch.setattr(discord_bot, "extract_link_metadata", read_link)
    monkeypatch.setattr(discord_bot, "refresh_plex_library", nothing)
    monkeypatch.setattr(discord_bot, "try_lidarr_playlist_download", lidarr)
    monkeypatch.setattr(discord_bot, "get_downloader_lock", lambda: Lock())
    monkeypatch.setattr(discord_bot, "get_downloader", lambda: Fake())
    monkeypatch.setattr(discord_bot, "get_user_library", lambda user: str(tmp_path))
    monkeypatch.setattr(discord_bot, "DISCORD_TO_PLEX_MAPPING", {"me": "u"})
    monkeypatch.setattr(discord_bot, "CYCLE_RUNNING", False)
    monkeypatch.setattr(discord_bot, "_any_cycle_running_file", lambda: False)
    monkeypatch.setattr(discord_bot, "PLEX_AVAILABLE", True)
    monkeypatch.setenv("PLEX_URL", "")                  # a Plex playlist would be logged as skipped, not made
    made = []
    monkeypatch.setattr(discord_bot.logger, "info", lambda msg, *a, **k: made.append(msg))
    author = SimpleNamespace(id=7, mention="<@7>", bot=False, display_name="me", name="me")
    link = "https://youtube.com/playlist?list=PLexampleAlbumPlaylist0000"
    asyncio.run(discord_bot._handle_request(discord_bot._RequestShim(author, SimpleNamespace(id=1), object(), link, 5),
                                            Private(), requested=True))
    assert len(calls) == 14
    assert {c[0] for c in calls} == {"Dofaa Aicixra"} and {c[2] for c in calls} == {"Piano Collections ZASUH ZEXYIXQ IV"}
    artist, title, album, url, kind, context = calls[12]
    assert title == "Piano: Ozebukoi" and url == "https://www.youtube.com/watch?v=vid00000005"
    assert kind == "music_request_youtube_playlist"
    assert "deezer_track=9000000121" in context and f"url={url}" in context
    assert not any("Creating Plex playlist" in m for m in made)     # the album is enough


# ── One video titled "Album - Track" ─────────────────────────────────────────
# "Zasuh Zexyixq VI Piano Collections - Qapbo's Theme" (217 s) names an album,
# which must not be filed as its artist.

SIJNU = "https://youtu.be/vid00000006?si=abc"
SUITE = [("Doli", 217), ("Rai", 141), ("Kezho", 220), ("Wvobuvm Rag", 152), ("Dfbilol", 202),
       ("The Hollow Orchard", 203), ("Gulls Wheel Over The Harbor Wall", 195), ("Jonas K Rude", 215),
       ("Mnprumc Tqaog", 156), ("The Guyimuco Battle", 153), ("Xeuy Song", 286), ("Nuhok", 187),
       ("Waltz de Mbirawo", 156)]


def _suite_deezer(artists=()):
    def get(path, **params):
        if path == "search/artist":
            return {"data": [{"name": n, "nb_fan": f} for n, f in artists]}
        if path == "search/album":
            q = params["q"].lower()
            data = []
            if "zasuh zexyixq vi" in q:
                data = [{"id": 900706691, "title": "Piano Collections ZASUH ZEXYIXQ VI"}]
            if q == "blue":
                data = [{"id": 1971, "title": "Blue"}]
            return {"data": data}
        if path == "album/1971":
            return {"id": 1971, "title": "Blue", "artist": {"name": "Yito Kenvbikr"}, "nb_tracks": 2,
                    "tracks": {"data": [{"id": 1, "title": "Oqn I Jurz", "duration": 214},
                                        {"id": 2, "title": "River", "duration": 245}]}}
        return {"id": 900706691, "title": "Piano Collections ZASUH ZEXYIXQ VI", "artist": {"name": "Dofaa Aicixra"},
                "nb_tracks": len(SUITE), "tracks": {"data": [{"id": 9000000291 + 10 * n, "title": f"Piano: {t}",
                                                            "duration": d} for n, (t, d) in enumerate(SUITE)]}}
    return get


class TestAVideoNamedAfterItsAlbum:
    def test_the_album_its_artist_and_the_track(self, monkeypatch):
        monkeypatch.setattr(album_match, "_get", _suite_deezer())
        found = album_match.album_for_song("Zasuh Zexyixq VI Piano Collections", "Qapbo's Theme", 217)
        assert (found["artist"], found["album"]) == ("Dofaa Aicixra", "Piano Collections ZASUH ZEXYIXQ VI")
        assert (found["track"]["title"], found["track"]["id"]) == ("Piano: Doli", 9000000291)   # same 3:37

    def test_a_title_on_the_album_wins_over_a_length(self, monkeypatch):
        monkeypatch.setattr(album_match, "_get", _suite_deezer())
        # 220 s is exactly "Kezho"'s length; the title says "Nuhok" (187 s, close enough).
        assert album_match.album_for_song("Zasuh Zexyixq VI Piano Collections", "Nuhok", 220)["track"]["title"] \
            == "Piano: Nuhok"

    def test_no_track_when_the_length_is_not_one_tracks(self, monkeypatch):
        monkeypatch.setattr(album_match, "_get", _suite_deezer())
        # 216 s: "Doli" (217) and "Jonas K Rude" (215) are both a second away.
        found = album_match.album_for_song("Zasuh Zexyixq VI Piano Collections", "Qapbo's Theme", 216)
        assert found["artist"] == "Dofaa Aicixra" and found["track"] is None

    def test_a_real_artist_is_left_alone(self, monkeypatch):
        monkeypatch.setattr(album_match, "_get", _suite_deezer(artists=[("Blue", 900000)]))
        assert album_match.album_for_song("Blue", "All Rise", 214) is None

    def test_a_name_that_is_only_part_of_an_album_name(self, monkeypatch):
        monkeypatch.setattr(album_match, "_get", _suite_deezer())
        assert album_match.album_for_song("Zasuh Zexyixq VI", "Qapbo's Theme", 217) is None

    def test_deezer_failing_changes_nothing(self):
        assert album_match.album_for_song("Zasuh Zexyixq VI Piano Collections", "Qapbo's Theme", 217) is None


def test_the_single_request_downloads_the_albums_track(monkeypatch, tmp_path):
    calls = []

    class Status:
        async def edit(self, content=None, embed=None):
            pass

    class Private:
        async def reply(self, text=None, embed=None, **kwargs):
            return Status()

        send = reply

    class Lock:
        async def async_acquire(self, timeout=30):
            return True

        def release(self):
            pass

    class Fake:
        def download_track(self, artist, title, album, url, kind, user, target, index, context):
            calls.append((artist, title, album, context))
            return {"success": True, "file_path": "/music/x.mp3", "download_tool": "deemix",
                    "metadata": {"artist": artist, "title": title, "source": "deezer"}}

    async def read_link(url, text=""):
        import link_extractor
        return link_extractor._build_variant_context({
            "type": "track", "artist": "Zasuh Zexyixq VI Piano Collections", "title": "Qapbo's Theme", "album": "",
            "source": "youtube", "url": "https://www.youtube.com/watch?v=vid00000006",
            "video_title": "Zasuh Zexyixq VI Piano Collections - Qapbo's Theme", "video_uploader": "SomeUploader",
            "video_duration": 217,
            "video_description": "Dofaa Aicixra composed and produced. Qapbo's Theme for Dtoebawoyb's Zasuh "
                                 "Zexyixq VI role-playing game. Piano Collection."}, url, "youtube")

    async def nothing(*a, **k):
        return None

    (tmp_path / "albums").mkdir()
    monkeypatch.setattr(album_match, "_get", _suite_deezer())
    monkeypatch.setattr(discord_bot, "REQUESTS_DB", str(tmp_path / "requests.json"))
    monkeypatch.setattr(discord_bot, "extract_link_metadata", read_link)
    monkeypatch.setattr(discord_bot, "refresh_plex_library", nothing)
    monkeypatch.setattr(discord_bot, "get_downloader_lock", lambda: Lock())
    monkeypatch.setattr(discord_bot, "get_downloader", lambda: Fake())
    monkeypatch.setattr(discord_bot, "get_user_library", lambda user: str(tmp_path))
    monkeypatch.setattr(discord_bot, "DISCORD_TO_PLEX_MAPPING", {"me": "u"})
    monkeypatch.setattr(discord_bot, "CYCLE_RUNNING", False)
    monkeypatch.setattr(discord_bot, "_any_cycle_running_file", lambda: False)
    author = SimpleNamespace(id=7, mention="<@7>", bot=False, display_name="me", name="me")
    asyncio.run(discord_bot._handle_request(discord_bot._RequestShim(author, SimpleNamespace(id=1), object(), SIJNU, 5),
                                            Private(), requested=True))
    [(artist, title, album, context)] = calls
    assert (artist, title, album) == ("Dofaa Aicixra", "Piano: Doli", "Piano Collections ZASUH ZEXYIXQ VI")
    assert "deezer_track=9000000291" in context and "video_title" not in context and "video_uploader" not in context
    assert "Zasuh Zexyixq VI Piano Collections -" not in context
    # The downloader keeps those names: nothing in the context names the album as an artist again.
    d = Downloader.__new__(Downloader)
    d._ai_confirms_uploader_is_performer = lambda *a: pytest.fail("no channel left to ask about")
    meta = d._resolve_effective_download_metadata(artist, title, album, context)
    assert (meta["artist"], meta["title"], meta["album"]) == ("Dofaa Aicixra", "Piano: Doli",
                                                              "Piano Collections ZASUH ZEXYIXQ VI")
