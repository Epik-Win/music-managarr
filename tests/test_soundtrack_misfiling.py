"""Soundtrack covers that must not split into look-alike albums:

* a short title-cased title next to an artist with a lowercase word ("Anime
  de Zaxop" – "Povpqo Ervakeaf") is not taken for swapped fields: the shape of
  the strings alone proves nothing;
* loose "Artist - Title.mp3" files in the root of albums/ (a deemix download
  that finished after its timeout) are filed into Artist/Album/.
"""
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import album_artist_merger as aam
from album_artist_merger import AlbumArtistMerger
from downloader import Downloader


def _dl(known=()):
    d = Downloader.__new__(Downloader)
    d._is_known_artist = lambda name: name in known
    return d


class TestSwap:
    def test_real_artist_with_a_small_word_is_not_flipped(self):
        d = _dl(known={"Anime de Zaxop"})
        for title in ("Povpqo Ervakeaf", "Alufm Avxeum", "Xuucixub Ijsusqeuy", "Hyuuvuvz Vkimups", "Jeqebix Xijpl"):
            assert d._clean_request_names("Anime de Zaxop", title) == ("Anime de Zaxop", title)

    def test_swapped_fields_are_still_flipped_when_the_title_is_the_artist(self):
        d = _dl(known={"Uzexihxukqu"})
        assert d._clean_request_names("Shiks Me to Zeba", "Uzexihxukqu") == ("Uzexihxukqu", "Shiks Me to Zeba")

    def test_shape_alone_never_flips(self):
        # Neither name confirmed as an artist (lookups unavailable): keep the order.
        assert _dl()._clean_request_names("Anime de Zaxop", "Povpqo Ervakeaf") == ("Anime de Zaxop", "Povpqo Ervakeaf")


class TestLateDeemix:
    def test_a_download_finishing_after_the_timeout_is_parked_outside_the_library(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
        library = tmp_path / "albums"
        library.mkdir()
        done = threading.Event()
        d = Downloader.__new__(Downloader)
        d._DEEMIX_TRACK_TIMEOUT = 0.2

        def slow_deemix(query, target_dir, *a):
            time.sleep(0.6)
            f = Path(target_dir) / "Czeji Kipeja - Naqvug One (Xuzit Version).mp3"
            f.write_bytes(b"x")
            return True, str(f), False

        d._download_with_deemix = slow_deemix
        real_park = d._park_late_download

        def park(path, query):
            real_park(path, query)
            done.set()

        d._park_late_download = park
        assert d._download_with_deemix_timeout("q", str(library), None, "Czeji Kipeja", "Dokjub Uqa") == (False, None, False)
        assert done.wait(5)
        assert list(library.iterdir()) == []                                   # nothing loose in albums/
        assert list((tmp_path / "data" / "late_downloads").rglob("*.mp3"))

    def test_a_download_in_time_is_returned_normally(self, tmp_path):
        d = Downloader.__new__(Downloader)
        d._DEEMIX_TRACK_TIMEOUT = 5
        d._download_with_deemix = lambda *a: (True, "/music/albums/A/B/c.mp3", False)
        assert d._download_with_deemix_timeout("q", str(tmp_path), None, "A", "c") == (True, "/music/albums/A/B/c.mp3", False)


class TestLooseTracks:
    def _merger(self, tmp_path, monkeypatch, tags, dry_run=False):
        def read(path):
            base = {"title": "", "album": "", "albumartist": "", "track": None, "disc": None,
                    "year": None, "albumid": "", "releasegroupid": ""}
            base.update(tags.get(Path(path).name, {}))
            return base
        monkeypatch.setattr(aam, "_read_track_tags", read)
        return AlbumArtistMerger(album_dir=str(tmp_path / "albums"), db_path=str(tmp_path / "m.db"),
                                 dry_run=dry_run)

    def test_loose_files_are_filed_into_existing_folders(self, tmp_path, monkeypatch):
        albums = tmp_path / "albums"
        (albums / "ECOJRO LICVE" / "＊~クョラムチソ~").mkdir(parents=True)
        (albums / "Czeji Kipeja" / "TV Apuzeqiiz DYEEWQ Original Soundtrack 1").mkdir(parents=True)
        (albums / "Ecojro Licve - _Impihedv.mp3").write_bytes(b"x")
        (albums / "Czeji Kipeja - mekoz zeevj to zibedj.mp3").write_bytes(b"x")
        (albums / "Yevtax Pbokx - Yupcuap.mp3").write_bytes(b"x")
        merger = self._merger(tmp_path, monkeypatch, {
            "Ecojro Licve - _Impihedv.mp3": {"albumartist": "Ecojro Licve", "album": "* Impihedv", "title": "*Impihedv"},
            "Czeji Kipeja - mekoz zeevj to zibedj.mp3": {"albumartist": "Czeji Kipeja", "title": "mekoz zeevj to zibedj",
                                                        "album": "TV Apuzeqiiz DYEEWQ Original Soundtrack 1"},
            "Yevtax Pbokx - Yupcuap.mp3": {"albumartist": "Yevtax Pbokx", "album": "X", "title": "Yupcuap"},
        })
        report = aam.MergeReport()
        merger._pass_file_loose_tracks(report)
        assert (albums / "ECOJRO LICVE" / "_ Impihedv").is_dir()          # joins the existing artist folder ('*' is sanitized)
        assert not (albums / "Ecojro Licve").exists()
        assert (albums / "Czeji Kipeja" / "TV Apuzeqiiz DYEEWQ Original Soundtrack 1" / "mekoz zeevj to zibedj.mp3").exists()
        assert (albums / "Yevtax Pbokx" / "X" / "Yupcuap.mp3").exists()
        assert report.loose_filed == 3
        assert not [p for p in albums.iterdir() if p.is_file()]

    def test_a_bracketed_release_is_not_filed_into_the_plain_album(self, tmp_path, monkeypatch):
        albums = tmp_path / "albums"
        (albums / "Pai ti" / "Zeba Is Zewa A Daey").mkdir(parents=True)
        (albums / "Pai ti - Boat (Classics).mp3").write_bytes(b"x")
        merger = self._merger(tmp_path, monkeypatch, {"Pai ti - Boat (Classics).mp3": {
            "albumartist": "Pai ti", "album": "Zeba is Zewa a Daey (Hhufbiyy Xirgu Sessions)",
            "title": "Zeba is Zewa a Daey (Hhufbiyy Xirgu Sessions)"}})
        merger._pass_file_loose_tracks(aam.MergeReport())
        assert (albums / "Pai ti" / "Zeba is Zewa a Daey (Hhufbiyy Xirgu Sessions)").is_dir()
        assert list((albums / "Pai ti" / "Zeba Is Zewa A Daey").iterdir()) == []

    def test_untagged_loose_file_and_dry_run_stay_put(self, tmp_path, monkeypatch):
        albums = tmp_path / "albums"
        albums.mkdir()
        (albums / "mystery.mp3").write_bytes(b"x")
        (albums / "Pai ti - Boat.mp3").write_bytes(b"x")
        merger = self._merger(tmp_path, monkeypatch, {"Pai ti - Boat.mp3": {"albumartist": "Pai ti", "title": "Boat"}},
                              dry_run=True)
        report = aam.MergeReport()
        merger._pass_file_loose_tracks(report)
        assert (albums / "mystery.mp3").exists() and (albums / "Pai ti - Boat.mp3").exists()
        assert report.loose_filed == 1                                        # counted, not moved
