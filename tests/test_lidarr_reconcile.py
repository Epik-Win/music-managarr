import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import album_artist_merger as aam
from album_artist_merger import AlbumArtistMerger
from lidarr_catalog import LidarrAlbum, LidarrCatalog, titles_match


def _catalog(tmp_path):
    """Lidarr owns K12 Xijpl, with its files on disk."""
    cat = LidarrCatalog("http://lidarr", "key")
    cat.loaded = True
    artist_path = str(tmp_path / "albums" / "K12")
    world = LidarrAlbum(id=7052, artist_id=706, artist_name="K12", artist_path=artist_path,
                        title="K12 Xijpl", year=2004,
                        release_group_id="ee032768-1965-3aec-850a-fdcf4bff51fa",
                        release_ids={"bfdc03e9-008b-34f9-90be-fdb3e8eba1fd"},
                        selected_release_id="bfdc03e9-008b-34f9-90be-fdb3e8eba1fd",
                        track_file_dir=str(tmp_path / "albums" / "K12" / "K12 Xijpl (2004)"))
    devils = LidarrAlbum(id=7053, artist_id=706, artist_name="K12", artist_path=artist_path,
                         title="Purur’s Night", year=2001, release_group_id="cdd5b9f6", track_file_dir="")
    forever = LidarrAlbum(id=7057, artist_id=706, artist_name="K12", artist_path=artist_path,
                          title="K12 Forever, Volume 1", year=2026, release_group_id="e2139643", track_file_dir="")
    for a in (world, devils, forever):
        cat.albums.append(a)
        cat._by_artist.setdefault("k12", []).append(a)
        for m in {a.release_group_id, *a.release_ids}:
            cat._by_mbid[m] = a
    cat._track_file_paths = set()
    cat.rescan = lambda folders: None
    return cat


def _touch(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"audio")
    return p


def _fake_tags(monkeypatch, table):
    """Tags keyed by file name; writes are recorded instead of touching files."""
    written = {}

    def read(path):
        base = {"title": "", "album": "", "albumartist": "", "track": None, "disc": None,
                "year": None, "albumid": "", "releasegroupid": ""}
        base.update(table.get(Path(path).name, {}))
        return base

    monkeypatch.setattr(aam, "_read_track_tags", read)
    monkeypatch.setattr(aam, "_write_album_tags", lambda path, album: written.__setitem__(Path(path).name, album.title))
    return written


class TestMatching:
    def test_hyphen_and_apostrophe_variants_match_lidarr(self, tmp_path):
        cat = _catalog(tmp_path)
        assert cat.match_album("K12", ["K-12 Xijpl"]).id == 7052
        assert cat.match_album("K-12", ["Pururs Night (2001)"]).id == 7053

    def test_names_in_other_scripts_keep_their_letters(self, tmp_path):
        # A non-Latin name must not reduce to "", or one Cyrillic artist's
        # album would match another's.
        from lidarr_catalog import compact
        assert compact("Детство") == "детство" and compact("Resuxké") == "resuxke"
        cat = _catalog(tmp_path)
        best = LidarrAlbum(id=9001, artist_id=901, artist_name="Баста", artist_path=str(tmp_path / "Баста"),
                           title="Best", year=2010, release_group_id="b1", track_file_dir="")
        cat.albums.append(best)
        cat._by_artist.setdefault(compact("Баста"), []).append(best)
        assert cat.match_album("Баста", ["Best"]).id == 9001
        assert cat.match_album("Земфира", ["Best"]) is None

    def test_mbid_alone_is_not_trusted(self, tmp_path):
        # A Reopbe Sewmol folder whose files carry "Kux It Be"'s MBID.
        cat = _catalog(tmp_path)
        assert cat.match_album("Someone Else", ["Anything"], ["bfdc03e9-008b-34f9-90be-fdb3e8eba1fd"]) is None
        assert cat.match_album("K12", ["Miscellaneous"], ["bfdc03e9-008b-34f9-90be-fdb3e8eba1fd"]) is None

    def test_mbid_tolerates_edition_noise(self, tmp_path):
        cat = _catalog(tmp_path)
        mbid = ["bfdc03e9-008b-34f9-90be-fdb3e8eba1fd"]
        assert cat.match_album("K12", ["K12 Xijpl (Bonus Track Version)"]).id == 7052  # brackets ignored
        assert cat.match_album("K12", ["K12 Xijpl Ed"]) is None                        # 0.89 < 0.92
        assert cat.match_album("K12", ["K12 Xijpl Ed"], mbid).id == 7052               # MBID lowers bar to 0.80

    def test_folder_name_must_agree_with_tags(self, tmp_path):
        cat = _catalog(tmp_path)
        bidwif = LidarrAlbum(id=3, artist_id=3, artist_name="Okik Takqut", artist_path="/m/Okik Takqut",
                             title="Takqutdabqd", year=2024, release_group_id="z")
        bj = LidarrAlbum(id=4, artist_id=4, artist_name="Jux Waru", artist_path="/m/Jux Waru",
                         title="2020", year=2020, release_group_id="w")
        assert cat.folder_agrees("Takqutdabqd 2.0", "Okik Takqut", bidwif, has_mbid=True) is False
        assert cat.folder_agrees("Qeyda Hic Site", "Numx Naftfef", bidwif, has_mbid=True) is False
        assert cat.folder_agrees("Jux Waru 2020", "Jux Waru", bj, has_mbid=False) is True
        assert cat.folder_agrees("K-12 Xijpl", "K12", cat.albums[0], has_mbid=False) is True

    def test_lidarr_folder_named_for_another_album_is_not_trusted(self, tmp_path):
        # Lidarr's "Vodj Jokzpioh" tracks sitting in "Another Vodj Jokzpioh … Vol. 10".
        cat = _catalog(tmp_path)
        sp = LidarrAlbum(id=5, artist_id=5, artist_name="Rij Nbjek", artist_path="/music/albums/Rij Nbjek",
                         title="Vodj Jokzpioh", year=1970, release_group_id="v",
                         track_file_dir="/music/albums/Rij Nbjek/Obexcas Fixr Sukbpiex_ The Guephun Miduob, Vol. 10")
        assert cat.album_dir(sp, allowed_roots=["/music/albums"]) == "/music/albums/Rij Nbjek/Vodj Jokzpioh (1970)"

    def test_slash_in_names_does_not_create_folders(self, tmp_path):
        cat = _catalog(tmp_path)
        slashed = LidarrAlbum(id=1, artist_id=1, artist_name="IZ/ZS", artist_path="/music/albums/IZ+ZS",
                           title="Bujy in Npevl", year=1980, release_group_id="x")
        assert cat.render_track_path(slashed, "Vahwf Pahwf", 1, 1, ".flac") == \
            "Bujy in Npevl (1980)/IZ+ZS - Bujy in Npevl - 01 - Vahwf Pahwf.flac"

    def test_an_artist_rooted_outside_the_library_resolves_to_the_album_root(self, tmp_path):
        # An artist imported from another folder keeps pointing there.
        cat = _catalog(tmp_path)
        cat.root_folders = [str(tmp_path / "albums")]
        ehoha = LidarrAlbum(id=2, artist_id=2, artist_name="Abare", artist_path=str(tmp_path / "imported" / "Abare"),
                            title="37", year=2011, release_group_id="y", track_file_dir="")
        assert cat.album_dir(ehoha, allowed_roots=[str(tmp_path / "albums")]) == \
            str(tmp_path / "albums" / "Abare" / "37 (2011)")
        assert cat.album_dir(ehoha, allowed_roots=[]) is None

    def test_words_in_brackets_may_be_written_without_them(self):
        from lidarr_catalog import titles_match_with_brackets as same
        assert same("Tides The Album Music From The Film", "Tides: The Album (Music From the Film)")
        assert same("Tides", "Tides (Deluxe)") and not same("Tides Vol 2", "Tides (Vol. 3)")
        assert not same("Tides The Album Music From The Film", "Tides: The Album (Songs of the Sea)")

    def test_different_numbers_never_match(self):
        assert titles_match("Greatest Hits Vol. 1", "Greatest Hits Vol. 2")[0] is False
        assert titles_match("K12 Xijpl", "K12 Forever, Volume 1")[0] is False
        assert titles_match("K12 Xijpl", "K-12 Xijpl")[0] is True

    def test_unrelated_album_does_not_match(self, tmp_path):
        assert _catalog(tmp_path).match_album("K12", ["Worldwide"]) is None

    def test_track_path_follows_lidarr_naming(self, tmp_path):
        cat = _catalog(tmp_path)
        world = cat.albums[0]
        assert cat.render_track_path(world, "My Recf", 6, 1, ".flac") == \
            "K12 Xijpl (2004)/K12 - K12 Xijpl - 06 - My Recf.flac"
        devils = cat.albums[1]
        assert cat.album_dir(devils).endswith("K12/Purur’s Night (2001)")


class TestReconcile:
    def _setup(self, tmp_path, monkeypatch, dry_run=False):
        """Lidarr's "K12 Xijpl" folder, and a second copy of the album filed
        under another spelling ("K-12 Xijpl")."""
        lidarr_dir = tmp_path / "albums" / "K12" / "K12 Xijpl (2004)"
        _touch(lidarr_dir / "K12 - K12 Xijpl - 06 - My Recf.flac")
        stray = tmp_path / "albums" / "K12" / "K-12 Xijpl"
        _touch(stray / "My Recf.mp3")
        _touch(stray / "Bonus Cut.mp3")
        written = _fake_tags(monkeypatch, {
            "K12 - K12 Xijpl - 06 - My Recf.flac": {"title": "My Recf", "album": "K12 Xijpl", "albumartist": "K12"},
            "My Recf.mp3": {"title": "My Recf", "album": "K-12 Xijpl", "albumartist": "K12", "track": 6},
            "Bonus Cut.mp3": {"title": "Bonus Cut", "album": "K-12 Xijpl", "albumartist": "K12", "track": 22},
        })
        merger = AlbumArtistMerger(album_dir=str(tmp_path / "albums"), db_path=str(tmp_path / "m.db"),
                                   lidarr=_catalog(tmp_path),
                                   quarantine_dir=str(tmp_path / "quarantine"), dry_run=dry_run)
        return merger, lidarr_dir, stray, written

    def test_a_copy_of_a_lidarr_track_is_left_for_the_song_pass(self, tmp_path, monkeypatch):
        # The reconcile does not decide duplicates; song_dedup does, with
        # lengths and version labels (covered in test_song_dedup).
        merger, lidarr_dir, stray, written = self._setup(tmp_path, monkeypatch)
        calls = []
        monkeypatch.setattr(merger, "_pass_song_dedup", lambda report: calls.append(report))
        merger.lidarr_reconcile()
        assert (stray / "My Recf.mp3").exists() and "My Recf.mp3" not in written
        assert (lidarr_dir / "K12 - K12 Xijpl - 06 - My Recf.flac").exists()
        assert len(calls) == 1

    def test_a_track_lidarr_lacks_moves_into_its_folder_with_its_naming(self, tmp_path, monkeypatch):
        merger, lidarr_dir, stray, written = self._setup(tmp_path, monkeypatch)
        merger.lidarr_reconcile()
        assert (lidarr_dir / "K12 - K12 Xijpl - 22 - Bonus Cut.mp3").exists()
        assert not (stray / "Bonus Cut.mp3").exists()

    def test_dry_run_changes_nothing(self, tmp_path, monkeypatch):
        merger, lidarr_dir, stray, written = self._setup(tmp_path, monkeypatch, dry_run=True)
        report = merger.lidarr_reconcile()
        assert (stray / "My Recf.mp3").exists() and (stray / "Bonus Cut.mp3").exists()
        assert not written
        assert report.lidarr_moves == 1


class TestSongsFiledUnderTheirSinger:
    """A song of another artist's soundtrack, filed under the one who sings it."""

    def _setup(self, tmp_path, monkeypatch, *albums_with_it, seconds=201.0, has_songs=True):
        cat = _catalog(tmp_path)
        for n, (title, length) in enumerate(albums_with_it):
            album = LidarrAlbum(id=9000 + n, artist_id=706, artist_name="K12", artist_path=cat.albums[0].artist_path,
                                title=title, year=2018, release_group_id=f"g{n}",
                                track_file_dir=str(tmp_path / "albums" / "K12" / f"{title} ({n})") if has_songs else "")
            cat.albums.append(album)
            cat._tracks[album.id] = [{"title": "Harbor", "absoluteTrackNumber": 9, "mediumNumber": 1,
                                      "duration": int(length * 1000)},
                                     {"title": "Lantern", "absoluteTrackNumber": 2, "mediumNumber": 1, "duration": 230000}]
        song = _touch(tmp_path / "albums" / "Ilo Marsh" / "Tides The Album Music From The Film" / "Harbor.mp3")
        _fake_tags(monkeypatch, {"Harbor.mp3": {"title": "Harbor", "album": "Tides The Album Music From The Film",
                                                "albumartist": "Ilo Marsh", "track": 9}})
        monkeypatch.setattr(aam, "_audio_seconds", lambda path: seconds)
        merger = AlbumArtistMerger(album_dir=str(tmp_path / "albums"), db_path=str(tmp_path / "m.db"), lidarr=cat,
                                   quarantine_dir=str(tmp_path / "quarantine"))
        merger._pass_lidarr_reconcile(aam.MergeReport())
        return song, tmp_path / "albums" / "K12"

    def test_it_joins_the_album_s_artist(self, tmp_path, monkeypatch):
        song, k12 = self._setup(tmp_path, monkeypatch, ("Tides: The Album (Music From the Film)", 200.0))
        assert not song.exists()
        assert [p.name for p in k12.rglob("*.mp3")] == ["K12 - Tides - The Album (Music From the Film) - 09 - Harbor.mp3"]

    def test_only_one_album_with_the_song_at_its_length_counts(self, tmp_path, monkeypatch):
        for albums, seconds in (((("Tides: The Album (Music From the Film)", 260.0),), 201.0),
                                ((("Tides: The Album", 200.0), ("Tides: The Album (Deluxe)", 200.0)), 201.0),
                                ((("Snow: The Album", 200.0),), 201.0)):
            song, _ = self._setup(tmp_path / str(seconds) / str(len(albums)) / albums[0][0][:4], monkeypatch, *albums,
                                  seconds=seconds)
            assert song.exists()

    def test_it_never_starts_the_album_under_another_name(self, tmp_path, monkeypatch):
        song, k12 = self._setup(tmp_path, monkeypatch, ("Tides: The Album (Music From the Film)", 200.0), has_songs=False)
        assert song.exists() and not list(k12.rglob("*.mp3"))


class FakePlexAlbum(SimpleNamespace):
    def tracks(self):
        return [SimpleNamespace(media=[SimpleNamespace(parts=[SimpleNamespace(file=f) for f in self.files])])]

    def merge(self, keys):
        self.merged = keys

    def editTitle(self, title):
        self.title = title


class TestPlexMerge:
    def test_lidarr_folder_album_survives_and_absorbs_the_split(self, tmp_path):
        cat = _catalog(tmp_path)
        lidarr_dir = cat.albums[0].track_file_dir
        good = FakePlexAlbum(ratingKey=67896, parentTitle="K12", title="K12 Xijpl", leafCount=23, addedAt=None,
                             files=["/srv/media" + lidarr_dir + "/x.flac"])
        split = FakePlexAlbum(ratingKey=67230, parentTitle="K12", title="K-12 Xijpl", leafCount=3, addedAt=None,
                              files=["/srv/media/music/albums/K12/K-12 Xijpl/x.mp3"])
        other = FakePlexAlbum(ratingKey=1, parentTitle="K12", title="K12 Forever, Volume 1", leafCount=15,
                              addedAt=None, files=[])
        section = SimpleNamespace(albums=lambda: [split, good, other], update=lambda: None)
        plex = SimpleNamespace(library=SimpleNamespace(section=lambda name: section))
        merger = AlbumArtistMerger(plex=plex, db_path=str(tmp_path / "m.db"), lidarr=cat)
        report = merger.plex_merge_split_albums()
        assert good.merged == ["67230"]
        assert not hasattr(split, "merged") and not hasattr(other, "merged")
        assert report.plex_album_merges == 1

    def _split(self, tmp_path, monkeypatch, *albums):
        """Plex albums of one artist: (ratingKey, title, files under albums/K12)."""
        monkeypatch.setenv("MUSIC_BASE_DIR", str(tmp_path))
        root = tmp_path / "albums"
        made, tracks = [], []
        for key, title, files in albums:
            made.append(FakePlexAlbum(ratingKey=key, parentTitle="K12", title=title, leafCount=len(files), addedAt=None,
                                      files=[]))
            for name in files:
                path = root / "K12" / name
                if not name.startswith("gone/"):
                    _touch(path)
                tracks.append(SimpleNamespace(parentRatingKey=key, media=[SimpleNamespace(
                    parts=[SimpleNamespace(file=str(path))])]))
        section = SimpleNamespace(albums=lambda: made, update=lambda: None, searchTracks=lambda: tracks)
        merger = AlbumArtistMerger(plex=SimpleNamespace(library=SimpleNamespace(section=lambda name: section)),
                                   db_path=str(tmp_path / "m.db"), lidarr=_catalog(tmp_path))
        monkeypatch.setattr(merger, "_all_album_roots", lambda: [str(root)])
        report = merger.plex_merge_split_albums()
        return {a.ratingKey: getattr(a, "merged", None) for a in made}, made, report

    def test_one_folder_is_one_album_whatever_plex_titled_it(self, tmp_path, monkeypatch):
        merged, made, report = self._split(
            tmp_path, monkeypatch,
            (1, "K12 Xijpl", ["K12 Xijpl (2004)/1.flac", "K12 Xijpl (2004)/2.flac"]),
            (2, "", ["K12 Xijpl (2004)/3.flac"]),
            (3, "K12 Forever, Volume 1", ["K12 Xijpl (2004)/4.flac", "gone/5.mp3"]),
            (4, "Purur's Night", ["Purur's Night/1.flac"]))
        assert merged == {1: ["2", "3"], 2: None, 3: None, 4: None} or merged == {1: ["3", "2"], 2: None, 3: None, 4: None}
        assert made[0].title == "K12 Xijpl" and report.plex_album_merges == 2

    def test_an_album_that_also_holds_another_folder_is_left_alone(self, tmp_path, monkeypatch):
        merged, _, report = self._split(
            tmp_path, monkeypatch,
            (1, "K12 Xijpl", ["K12 Xijpl (2004)/1.flac", "Purur's Night/1.flac"]),
            (2, "K12 Forever, Volume 1", ["K12 Xijpl (2004)/2.flac"]))
        assert merged == {1: None, 2: None} and report.plex_album_merges == 0


class TestUnfinishedAlbums:
    def test_only_what_lidarr_will_not_complete(self, monkeypatch):
        cat = LidarrCatalog("http://lidarr", "key")
        album = lambda i, monitored, have, total: {
            "id": i, "artistId": 1, "title": f"Album {i}", "monitored": monitored, "foreignAlbumId": f"g{i}",
            "statistics": {"trackFileCount": have, "totalTrackCount": total}}
        answers = {"config/naming": {}, "rootfolder": [],
                   "artist": [{"id": 1, "artistName": "K12", "path": "/music/albums/K12", "monitored": True,
                               "statistics": {"trackFileCount": 4}}],
                   "album": [album(1, False, 2, 15), album(2, True, 2, 15), album(3, False, 15, 15)],
                   "trackfile": [{"id": 7, "albumId": 1, "path": "/music/albums/K12/Album 1/1.mp3"}]}
        monkeypatch.setattr(cat, "_get", lambda path, **params: answers[path])
        assert cat.load().album_files() == ({"/music/albums/K12/Album 1/1.mp3": 1}, {1})
