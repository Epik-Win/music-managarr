"""Soundtrack covers that must not split into look-alike albums:

* a short title-cased title next to an artist with a lowercase word ("Anime
  de Jibab" – "Zijggu Ovjegueg") is not taken for swapped fields: the shape of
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
        d = _dl(known={"Anime de Jibab"})
        for title in ("Zijggu Ovjegueg", "Idolr Iwfiib", "Waonesif Enkotruol", "Wsoifahr Mdokevh", "Wopipoj Boswj"):
            assert d._clean_request_names("Anime de Jibab", title) == ("Anime de Jibab", title)

    def test_swapped_fields_are_still_flipped_when_the_title_is_the_artist(self):
        d = _dl(known={"Iwinewvojhe"})
        assert d._clean_request_names("Zcuwk Me to Lufi", "Iwinewvojhe") == ("Iwinewvojhe", "Zcuwk Me to Lufi")

    def test_shape_alone_never_flips(self):
        # Neither name confirmed as an artist (lookups unavailable): keep the order.
        assert _dl()._clean_request_names("Anime de Jibab", "Zijggu Ovjegueg") == ("Anime de Jibab", "Zijggu Ovjegueg")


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
            f = Path(target_dir) / "Mduwo Macici - Kefhin One (Napah Version).mp3"
            f.write_bytes(b"x")
            return True, str(f), False

        d._download_with_deemix = slow_deemix
        real_park = d._park_late_download

        def park(path, query):
            real_park(path, query)
            done.set()

        d._park_late_download = park
        assert d._download_with_deemix_timeout("q", str(library), None, "Mduwo Macici", "Number One") == (False, None, False)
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
        (albums / "UPUCFI VUVSI" / "＊~クョラムチソ~").mkdir(parents=True)
        (albums / "Mduwo Macici" / "TV Evokoceal ZLIUGD Original Soundtrack 1").mkdir(parents=True)
        (albums / "Upucfi Vuvsi - _Erlenowr.mp3").write_bytes(b"x")
        (albums / "Mduwo Macici - kopum zeevj to zibedj.mp3").write_bytes(b"x")
        (albums / "Sabduj Mribh - Babylon.mp3").write_bytes(b"x")
        merger = self._merger(tmp_path, monkeypatch, {
            "Upucfi Vuvsi - _Erlenowr.mp3": {"albumartist": "Upucfi Vuvsi", "album": "* Erlenowr", "title": "*Erlenowr"},
            "Mduwo Macici - kopum zeevj to zibedj.mp3": {"albumartist": "Mduwo Macici", "title": "kopum zeevj to zibedj",
                                                        "album": "TV Evokoceal ZLIUGD Original Soundtrack 1"},
            "Sabduj Mribh - Babylon.mp3": {"albumartist": "Sabduj Mribh", "album": "X", "title": "Babylon"},
        })
        report = aam.MergeReport()
        merger._pass_file_loose_tracks(report)
        assert (albums / "UPUCFI VUVSI" / "_ Erlenowr").is_dir()          # joins the existing artist folder ('*' is sanitized)
        assert not (albums / "Upucfi Vuvsi").exists()
        assert (albums / "Mduwo Macici" / "TV Evokoceal ZLIUGD Original Soundtrack 1" / "kopum zeevj to zibedj.mp3").exists()
        assert (albums / "Sabduj Mribh" / "X" / "Babylon.mp3").exists()
        assert report.loose_filed == 3
        assert not [p for p in albums.iterdir() if p.is_file()]

    def test_a_bracketed_release_is_not_filed_into_the_plain_album(self, tmp_path, monkeypatch):
        albums = tmp_path / "albums"
        (albums / "Vuu ti" / "Lufi Is Luzi A Zoaj").mkdir(parents=True)
        (albums / "Vuu ti - Boat (Classics).mp3").write_bytes(b"x")
        merger = self._merger(tmp_path, monkeypatch, {"Vuu ti - Boat (Classics).mp3": {
            "albumartist": "Vuu ti", "album": "Lufi is Luzi a Zoaj (Wmizmuth Subhi Sessions)",
            "title": "Lufi is Luzi a Zoaj (Wmizmuth Subhi Sessions)"}})
        merger._pass_file_loose_tracks(aam.MergeReport())
        assert (albums / "Vuu ti" / "Lufi is Luzi a Zoaj (Wmizmuth Subhi Sessions)").is_dir()
        assert list((albums / "Vuu ti" / "Lufi Is Luzi A Zoaj").iterdir()) == []

    def test_untagged_loose_file_and_dry_run_stay_put(self, tmp_path, monkeypatch):
        albums = tmp_path / "albums"
        albums.mkdir()
        (albums / "mystery.mp3").write_bytes(b"x")
        (albums / "Vuu ti - Boat.mp3").write_bytes(b"x")
        merger = self._merger(tmp_path, monkeypatch, {"Vuu ti - Boat.mp3": {"albumartist": "Vuu ti", "title": "Boat"}},
                              dry_run=True)
        report = aam.MergeReport()
        merger._pass_file_loose_tracks(report)
        assert (albums / "mystery.mp3").exists() and (albums / "Vuu ti - Boat.mp3").exists()
        assert report.loose_filed == 1                                        # counted, not moved
