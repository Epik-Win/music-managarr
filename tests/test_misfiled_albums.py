"""Albums Plex files wrongly, and albums with nothing real to show:

* an album under an artist it doesn't belong to although its files are
  tagged correctly (Plex keeps a local album under the artist it was first
  filed under): the daily scan compares Plex's artist with the files';
* "Miscellaneous" albums (a placeholder written when no album is known) are
  looked up like any other unknown album;
* an album with no art of its own showing its artist's picture does not count
  as having artwork.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import artwork
import fix_metadata
import metadata_repair as mr
import plex_refile

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 4096


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setattr(mr, 'ask_local_ai', lambda system, prompt: None)
    monkeypatch.delenv('PLEX_REFILE_ENABLED', raising=False)


@pytest.fixture
def mp3(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    path = tmp_path / "in" / "song.mp3"
    path.parent.mkdir()
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                    "-t", "1", "-q:a", "9", str(path)], check=True)
    return path


# ── Miscellaneous and borrowed artwork ──────────────────────────────────────

def _track(key='1', title='Song', album='Album', artist='Artist', thumb=None, album_key='50'):
    return SimpleNamespace(ratingKey=key, title=title, parentTitle=album, grandparentTitle=artist,
                           originalTitle='', parentRatingKey=album_key,
                           parentThumb=thumb if thumb is not None else f'/library/metadata/{album_key}/thumb/1')


class TestPlaceholdersAndArt:
    def test_miscellaneous_album_needs_repair(self):
        assert mr.needs_repair(_track(album='Miscellaneous')) == 'unknown album'
        assert mr.needs_repair(_track(album='Misc.')) == 'unknown album'

    def test_miscellaneous_album_tag_is_not_known(self, monkeypatch):
        class Tags(dict):
            pass
        monkeypatch.setattr('mutagen.File', lambda p, easy=True: Tags(
            artist=['Reopbe Sewmol'], album=['Miscellaneous'], title=['Caxi Waho']))
        assert mr.file_tag_meta('/music/x.flac')['album'] == ''

    def test_artist_picture_on_album_counts_as_missing_art(self):
        kalo = _track(album='A Single Ruvig', artist='Yiwu Kucofi', album_key='69133',
                      thumb='/library/metadata/31523/thumb/1791361981')
        assert mr.needs_repair(kalo) == mr.NO_ARTWORK
        assert mr.needs_repair(_track()) is None

    def test_one_track_per_album_for_artwork_with_its_own_budget(self):
        def album(key, n, thumb):
            tracks = [_track(f'{key}{i}', album=f'Album {key}', album_key=key,
                             thumb=thumb or f'/library/metadata/{key}/thumb/1') for i in range(n)]
            return SimpleNamespace(title=f'Album {key}', parentTitle='Artist', ratingKey=key,
                                   thumb=thumb, tracks=lambda: tracks)
        borrowed = [album(str(k), 3, '/library/metadata/9/thumb/1') for k in range(10, 14)]
        unknown = SimpleNamespace(title='[Unknown Album]', parentTitle='X', ratingKey='20',
                                  thumb='/library/metadata/20/thumb/1',
                                  tracks=lambda: [_track(f'u{i}', album='[Unknown Album]', album_key='20') for i in range(3)])
        found = mr.find_candidates(SimpleNamespace(albums=lambda: borrowed + [unknown]), set(), limit=3)
        reasons = [(t.ratingKey, r) for t, r in found]
        # metadata repairs keep their full budget; one artwork track per album
        assert reasons[:3] == [('u0', 'unknown album'), ('u1', 'unknown album'), ('u2', 'unknown album')]
        assert reasons[3:] == [('100', mr.NO_ARTWORK), ('110', mr.NO_ARTWORK), ('120', mr.NO_ARTWORK)]

    def test_embedded_art_is_written_out_as_folder_cover(self, mp3):
        artwork.embed_art(str(mp3), JPEG)
        assert artwork.ensure_artwork(str(mp3), {}) == "folder cover from embedded art"
        assert (mp3.parent / "cover.jpg").read_bytes() == JPEG
        assert artwork.ensure_artwork(str(mp3), {}) == "present"


# ── detection ───────────────────────────────────────────────────────────────

def _plex_track(key, album_key, path, rating=None, plays=0, artist='?'):
    part = SimpleNamespace(file=path)
    return SimpleNamespace(ratingKey=key, parentRatingKey=album_key, title=os.path.basename(path),
                           userRating=rating, viewCount=plays, grandparentTitle=artist,
                           media=[SimpleNamespace(parts=[part])])


def _album(key, title, artist, artist_key, guid=None):
    return SimpleNamespace(ratingKey=key, title=title, parentTitle=artist, parentRatingKey=artist_key,
                           guid=guid or f'local://{key}')


class FakeSection:
    def __init__(self, albums, tracks):
        self._albums, self._tracks = albums, tracks
        self.refreshing = False
        self.calls = []

    def albums(self):
        return self._albums

    def searchTracks(self):
        return self._tracks

    def reload(self):
        pass

    def update(self, path=None):
        self.calls.append('update')

    def emptyTrash(self):
        self.calls.append('emptyTrash')


@pytest.fixture
def library(tmp_path):
    """Files on disk + the tags each one carries."""
    tags = {}

    def add(rel, albumartist, artist=None, other=''):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'audio')
        tags[str(p)] = {'albumartist': albumartist, 'artist': artist or albumartist, 'other': other}
        return str(p)
    return SimpleNamespace(add=add, tags=tags, root=tmp_path)


def _find(section, library):
    return plex_refile.find_misfiled(section, read_tags=lambda p: library.tags.get(p, {}))


class TestFindMisfiled:
    def test_sink_artist_albums_are_plex_errors(self, library):
        predator = library.add('albums/Svayf Ibabu/Svayf Ibabu/Bufhaam.mp3', 'Svayf Ibabu')
        bear = library.add('albums/Mnoi Xuz/Yucihjid Me/Yucihjid Me.mp3', 'Mnoi Xuz')
        own = library.add('albums/Juzm Vuqmip/Breakwater/Time.mp3', 'Juzm Vuqmip')
        section = FakeSection(
            [_album('1', 'Svayf Ibabu', 'Juzm Vuqmip', '130'), _album('2', 'Yucihjid Me', 'Juzm Vuqmip', '130'),
             _album('3', 'Breakwater', 'Juzm Vuqmip', '130')],
            [_plex_track('11', '1', predator), _plex_track('21', '2', bear), _plex_track('31', '3', own)])
        found = _find(section, library)
        assert sorted((m.tagged_artist, m.verdict) for m in found) == sorted([
            ('Mnoi Xuz', plex_refile.SINK), ('Svayf Ibabu', plex_refile.SINK)])

    def test_credited_or_respelled_artist_is_not_misfiled(self, library):
        kuvmm = library.add('albums/Motjr Huháp/Zt Alxaroayqo/x.mp3', 'Motjr Huháp')
        tuv = library.add('albums/Nih Apngrguhb/Sonatas/x.flac', 'Nih Apngrguhb', 'Nih Apngrguhb, Fuleuy Noleşeb')
        jizr = library.add('albums/The Gnuaqg Vanv Afxor/EP/x.mp3', 'The Gnuaqg Vanv Afxor')
        vifez = library.add('albums/MÖYÜN DU MON/Inhale/x.mp3', 'MÖYÜN DU MON')
        section = FakeSection(
            [_album('2', 'Zt Alxaroayqo', 'Motjr Huhap', '6'), _album('3', 'Sonatas', 'Fuleuy Noleşeb', '7'),
             _album('4', 'EP', 'Gnuaqg Vanv Afxor', '8'), _album('5', 'Ihqanu / Odbope', 'MÖYÜN', '9')],
            [_plex_track('21', '2', kuvmm), _plex_track('31', '3', tuv), _plex_track('41', '4', jizr),
             _plex_track('51', '5', vifez)])
        assert _find(section, library) == []

    def test_placeholder_artist_files_are_their_own_case(self, library):
        rain = library.add('albums/Unknown/Rain/x.mp3', 'Unknown')
        imgud = library.add('albums/Lost/The Rbuig of Qoqoqseaw/x.mp3', 'Lost')
        section = FakeSection(
            [_album('1', 'Rain', 'Juzm Vuqmip', '130'), _album('2', 'The Rbuig of Qoqoqseaw', 'Juzm Vuqmip', '130')],
            [_plex_track('11', '1', rain), _plex_track('21', '2', imgud)])
        found = _find(section, library)
        # never re-filed as-is (Plex would sink them again), and they don't
        # make Juzm Vuqmip a sink on their own
        assert [m.verdict for m in found] == [plex_refile.PLACEHOLDER, plex_refile.PLACEHOLDER]

    def test_combined_plex_artist_goes_under_the_files_artist(self, library):
        zirsk = library.add('albums/Bakmz G/FELI MACSE/x.mp3', 'Bakmz G')
        section = FakeSection([_album('1', 'FELI MACSE', 'Bakmz G/Vudpi Yusamle', '5')], [_plex_track('11', '1', zirsk)])
        [m] = _find(section, library)
        assert m.verdict == plex_refile.COMBINED

    def test_one_acts_name_with_and_is_not_a_combined_credit(self, library):
        koco = library.add('albums/Niqu/Obexcas Htaojk/x.mp3', 'Niqu')
        ztuvuf = library.add('albums/Tnibex Nuwcewhros/Tnibex Live/x.mp3', 'Tnibex Nuwcewhros')
        section = FakeSection([_album('1', 'Obexcas Htaojk', 'Niqu and the Kikj', '5'),
                               _album('2', 'Tnibex Live', 'Tnibex Nuwcewhros, Jr.', '6')],
                              [_plex_track('11', '1', koco), _plex_track('21', '2', ztuvuf)])
        assert _find(section, library) == []

    def test_matched_albums_and_missing_files_are_skipped(self, library):
        f = library.add('albums/Ouzvj, Dojc & Fohi/I Am/x.flac', 'Ouzvj, Dojc & Fohi')
        section = FakeSection(
            [_album('1', 'I Am', 'Somebody Else', '5', guid='plex://album/abc'),
             _album('2', 'Gone', 'Somebody Else', '5')],
            [_plex_track('11', '1', f), _plex_track('21', '2', str(library.root / 'missing.mp3'))])
        assert _find(section, library) == []

    def test_untouched_other_artist_tags_count_as_credit(self, library):
        ziidrej = library.add('albums/Reopbe Sewmol/Miscellaneous/Harbor\'s In Blue.flac', 'Reopbe Sewmol',
                              other='The Jauyzil')
        section = FakeSection([_album('1', 'Miscellaneous', 'The Jauyzil', '5')], [_plex_track('11', '1', ziidrej)])
        assert _find(section, library) == []

    def test_single_stray_album_is_unclear(self, library):
        jay = library.add('albums/KO-LUNE/The Ytuisfimk/x.mp3', 'KO-LUNE')
        section = FakeSection([_album('1', 'The Ytuisfimk', 'Atalop', '5')], [_plex_track('11', '1', jay)])
        [m] = _find(section, library)
        assert m.verdict == plex_refile.UNCLEAR and m.plex_artist == 'Atalop'


# ── the daily pass ──────────────────────────────────────────────────────────

class TestMixedAlbums:
    """Songs Plex shows in another album than their own."""

    def _find(self, tmp_path, monkeypatch, title, *songs):
        """`songs`: (folder, album tag) of each song Plex shows in `title`."""
        monkeypatch.setenv('DATA_DIR', str(tmp_path))
        tags, tracks = {}, []
        for n, (folder, tag) in enumerate(songs):
            path = tmp_path / 'albums' / 'Sora Vale' / folder / f'{n}.mp3'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'audio')
            tags[str(path)] = tag
            tracks.append(_plex_track(str(10 + n), '1', str(path)))
        section = FakeSection([_album('1', title, 'Sora Vale', '5', guid='plex://album/1')], tracks)
        self.again = lambda: plex_refile.find_mixed(section, read_album=tags.get)
        return [(m.verdict, sorted(os.path.basename(p) for p in m.paths)) for m in self.again()]

    def test_the_songs_of_the_album_plex_names_stay(self, tmp_path, monkeypatch):
        assert self._find(tmp_path, monkeypatch, 'Tides', ('Tides (1990)', 'Tides'), ('Harbor Lights (1994)', 'Harbor Lights'),
                          ('Harbor Lights (1994)', 'Harbor Lights')) == [(plex_refile.MIXED, ['1.mp3', '2.mp3'])]

    def test_editions_and_spellings_are_one_album(self, tmp_path, monkeypatch):
        assert self._find(tmp_path, monkeypatch, 'Tides', ('Tides (1990)', 'Tides'), ('TIDES_', 'TIDES!'),
                          ('Tides Deluxe Edition (Explicit)', 'Tides Deluxe Edition (Explicit)'),
                          ('Tides (Remastered)', 'Tides (Remastered)')) == []

    def test_a_folder_that_disagrees_with_the_tag_says_nothing(self, tmp_path, monkeypatch):
        assert self._find(tmp_path, monkeypatch, 'Tides', ('Tides', 'Tides'), ('Paper Boats', 'Tides: The Encore'),
                          ('Lost', 'Unknown Album')) == []

    def test_an_album_named_after_its_one_single(self, tmp_path, monkeypatch):
        assert self._find(tmp_path, monkeypatch, 'Lantern (edit) - Single', ('Lantern', 'Lantern (edit) - Single'),
                          ('Harbor (2001)', 'Harbor'), ('Harbor (2001)', 'Harbor')) == \
            [(plex_refile.MIXED, ['1.mp3', '2.mp3'])]

    def test_a_name_none_of_the_songs_has_leaves_it_to_the_most_songs(self, tmp_path, monkeypatch):
        assert self._find(tmp_path, monkeypatch, '', ('Harbor', 'Harbor'), ('Harbor', 'Harbor'), ('Tides', 'Tides')) == \
            [(plex_refile.MIXED, ['2.mp3'])]

    def test_each_song_is_refiled_once(self, tmp_path, monkeypatch):
        assert self._find(tmp_path, monkeypatch, 'Tides', ('Tides', 'Tides'), ('Harbor', 'Harbor'))
        plex_refile.note_tried(self.again())
        assert self.again() == []


class TestSharedArtists:
    """One artist entry in Plex with two artists' songs, named after either."""

    def _plex(self, tmp_path, monkeypatch, name, matched_to, *songs, renames=True, joins_all=False):
        """An entry called `name` that Plex matched to `matched_to`, holding
        `songs`: (artist, title, rating, credited artists). A song Plex scans
        joins the entry matched to its artist, or gets a new one."""
        monkeypatch.setenv('MUSIC_BASE_DIR', str(tmp_path / 'music'))
        monkeypatch.setenv('HOST_MUSIC_BASE_PATH', str(tmp_path / 'host'))
        monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
        monkeypatch.setattr(plex_refile.time, 'sleep', lambda s: None)
        tags, tracks, entries, identity, albums = {}, {}, {}, {}, {}
        keys = iter(range(100, 900))
        self.refreshed = []

        def entry(title, is_really):
            key = str(next(keys))
            identity[key] = is_really

            def refresh():
                self.refreshed.append(title)
                if renames:
                    entries[key].title = is_really
            entries[key] = SimpleNamespace(ratingKey=key, title=title, refresh=refresh)
            return key

        def scan_in(path, key, rating=None):
            artist = tags[path]['albumartist']
            album = albums.setdefault((key, artist), RatedTrack(ratingKey=str(next(keys)), title=f'{artist} album',
                                                                parentTitle=entries[key].title, addedAt='2026-04-16'))
            track = RatedTrack(**vars(_plex_track(str(next(keys)), album.ratingKey, path)), addedAt='2026-04-16')
            track.grandparentRatingKey, track.grandparentTitle, track.userRating = key, entries[key].title, rating
            tracks[path] = track

        first = entry(name, matched_to)
        for artist, title, rating, credited in songs:
            path = tmp_path / 'music' / 'albums' / artist / f'{artist} album' / f'{title}.mp3'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'audio')
            tags[str(path)] = {'albumartist': artist, 'artist': credited or artist, 'other': ''}
            scan_in(str(path), first, rating)

        def update(path=None):
            for path, t in tags.items():
                if os.path.exists(path) and path not in tracks:
                    artist = t['albumartist']
                    scan_in(path, first if joins_all else
                            next((k for k, who in identity.items() if who == artist), None) or entry(artist, artist))

        def empty_trash():
            for path in [p for p in tracks if not os.path.exists(p)]:
                del tracks[path]

        def fetch(key):
            for item in [*entries.values(), *albums.values(), *tracks.values()]:
                if item.ratingKey == str(key):
                    return item
            raise LookupError(key)
        section = FakeSection([], [])
        section.albums, section.searchTracks = lambda: list(albums.values()), lambda: list(tracks.values())
        section.searchArtists = lambda: list(entries.values())
        section.update, section.emptyTrash = update, empty_trash
        section._server = SimpleNamespace(fetchItem=fetch, fetchItems=lambda ekey: [
            t for t in tracks.values() if t.ratingKey in ekey.rsplit('/', 1)[1].split(',')])
        self.section, self.tags, self.tracks, self.entries = section, tags, tracks, entries
        return plex_refile.find_shared_artists(section, read_tags=tags.get)

    def _separate(self, found):
        return plex_refile.separate_artists(self.section, found, accounts=[('admin', self.section._server)],
                                            read_tags=self.tags.get)

    def _shown(self):
        """{song: the name of the artist entry Plex shows it under}"""
        return {os.path.basename(p)[:-4]: self.entries[t.grandparentRatingKey].title for p, t in self.tracks.items()}

    def test_one_stray_song_gave_a_discography_its_name(self, tmp_path, monkeypatch):
        found = self._plex(tmp_path, monkeypatch, 'Ilo Marsh', 'Sora Vale', ('Ilo Marsh', 'Guitar', 10.0, ''),
                           ('Sora Vale', 'Harbor', 8.0, ''), ('Sora Vale', 'Lantern', None, ''))
        before = {p: t.ratingKey for p, t in self.tracks.items()}
        assert [(m.tagged_artist, len(m.paths)) for m in found[0].first] == [('Ilo Marsh', 1)]
        report = self._separate(found)
        assert self._shown() == {'Guitar': 'Ilo Marsh', 'Harbor': 'Sora Vale', 'Lantern': 'Sora Vale'}
        moved = [os.path.basename(p) for p, t in self.tracks.items() if t.ratingKey != before[p]]
        assert moved == ['Guitar.mp3'] and report['failed'] == []           # the discography never moved
        assert next(t.userRating for p, t in self.tracks.items() if 'Guitar' in p) == 10.0

    def test_songs_that_come_straight_back_own_the_entry(self, tmp_path, monkeypatch):
        found = self._plex(tmp_path, monkeypatch, 'Ilo Marsh', 'Sora Vale', ('Ilo Marsh', 'Guitar', None, ''),
                           ('Sora Vale', 'Harbor', None, ''))
        assert [m.tagged_artist for m in found[0].first] == ['Sora Vale']
        report = self._separate(found)
        assert self._shown() == {'Guitar': 'Ilo Marsh', 'Harbor': 'Sora Vale'} and report['failed'] == []

    def test_an_entry_with_its_right_name_only_loses_the_stray(self, tmp_path, monkeypatch):
        found = self._plex(tmp_path, monkeypatch, 'Ilo Marsh', 'Ilo Marsh', ('Ilo Marsh', 'Guitar', None, ''),
                           ('Ilo Marsh', 'Strings', None, ''), ('Sora Vale', 'Harbor', None, ''))
        self._separate(found)
        assert self._shown() == {'Guitar': 'Ilo Marsh', 'Strings': 'Ilo Marsh', 'Harbor': 'Sora Vale'}
        assert self.refreshed == []

    def test_credited_guests_and_several_others_are_not_shared_entries(self, tmp_path, monkeypatch):
        assert self._plex(tmp_path / 'a', monkeypatch, 'Ilo Marsh', 'Ilo Marsh', ('Ilo Marsh', 'Guitar', None, ''),
                          ('Sora Vale', 'Duet', None, 'Sora Vale, Ilo Marsh')) == []
        assert self._plex(tmp_path / 'b', monkeypatch, 'Ilo Marsh', 'Ilo Marsh', ('Ilo Marsh', 'Guitar', None, ''),
                          ('Sora Vale', 'Harbor', None, ''), ('Nuri Teal', 'Snow', None, '')) == []

    def test_when_plex_keeps_both_the_entry_is_named_after_its_match(self, tmp_path, monkeypatch):
        found = self._plex(tmp_path, monkeypatch, 'Ilo Marsh', 'Sora Vale', ('Ilo Marsh', 'Guitar', None, ''),
                           ('Sora Vale', 'Harbor', None, ''), ('Sora Vale', 'Lantern', None, ''), joins_all=True)
        report = self._separate(found)
        assert set(self._shown().values()) == {'Sora Vale'} and self.refreshed == ['Ilo Marsh']
        assert report['failed'] == [("artist entry 'Ilo Marsh'", 'Plex put both artists in it again')]
        assert report['refiled'][-1] == ("artist entry 'Ilo Marsh'", 'Sora Vale')

    def test_an_entry_plex_does_not_refresh_gets_its_catalogue_name(self, tmp_path, monkeypatch):
        found = self._plex(tmp_path, monkeypatch, 'Ilo Marsh', 'Sora Vale', ('Ilo Marsh', 'Guitar', None, ''),
                           ('Sora Vale', 'Harbor', None, ''), ('Sora Vale', 'Lantern', None, ''),
                           renames=False, joins_all=True)
        for e in self.entries.values():
            e.editTitle = lambda title, e=e: setattr(e, 'title', title)
        monkeypatch.setattr(plex_refile, 'catalogue_name', lambda server, entry: 'Sora Vale')
        report = self._separate(found)
        assert set(self._shown().values()) == {'Sora Vale'} and report['refiled'][-1][1] == 'Sora Vale'

    def test_two_artists_on_one_album_stay_together(self, tmp_path, monkeypatch):
        songs = (('Ilo Marsh', 'Guitar', None, ''), ('Sora Vale', 'Harbor', None, ''))
        assert self._plex(tmp_path, monkeypatch, 'Ilo Marsh', 'Ilo Marsh', *songs)
        one_album = next(iter(self.tracks.values())).parentRatingKey
        for track in self.tracks.values():
            track.parentRatingKey = one_album
        assert plex_refile.find_shared_artists(self.section, read_tags=self.tags.get) == []

    def test_each_entry_is_tried_once_and_a_kept_name_is_reported(self, tmp_path, monkeypatch):
        monkeypatch.setattr(plex_refile, 'catalogue_name', lambda server, entry: '')
        found = self._plex(tmp_path, monkeypatch, 'Ilo Marsh', 'Sora Vale', ('Ilo Marsh', 'Guitar', None, ''),
                           ('Sora Vale', 'Harbor', None, ''), ('Sora Vale', 'Lantern', None, ''), renames=False)
        assert [why for _, why in self._separate(found)['failed']] == ['Plex did not rename it to Sora Vale']
        assert plex_refile._tried_before() == found[0].paths


class TestRepairMisfiled:
    def _misfiled(self, verdict, plex='Atalop', tagged='KO-LUNE'):
        t = _plex_track('11', '1', '/music/albums/x/y/z.mp3')
        return plex_refile.Misfiled(_album('1', 'The Ytuisfimk', plex, '5'), [t], plex, tagged,
                                    verdict=verdict, paths=['/music/albums/x/y/z.mp3'])

    def _run(self, monkeypatch, found, side=None, enabled=False, dry_run=False, mixed=(), shared=()):
        monkeypatch.setattr(plex_refile, 'find_misfiled', lambda section: found)
        monkeypatch.setattr(plex_refile, 'find_mixed', lambda section: list(mixed))
        monkeypatch.setattr(plex_refile, 'find_shared_artists', lambda section: list(shared))
        monkeypatch.setattr(plex_refile, 'restore_staged', lambda root=None: 0)
        monkeypatch.setattr(fix_metadata, '_file_path', lambda t: '/music/albums/x/y/z.mp3')
        monkeypatch.setattr(mr, 'fingerprint_side', lambda *a: side)
        applied, refiled = [], []
        monkeypatch.setattr(mr, 'apply_fix', lambda t, fp, meta: applied.append(meta) or True)
        monkeypatch.setattr(plex_refile, 'refile', lambda section, albums: refiled.extend(albums) or
                            {'refiled': [(m.label, m.tagged_artist) for m in albums], 'failed': [], 'ratings': 0})
        if enabled:
            monkeypatch.setenv('PLEX_REFILE_ENABLED', 'true')
        stats, unresolved = mr.repair_misfiled(object(), set(), budget=5, dry_run=dry_run)
        return stats, unresolved, applied, refiled

    def test_refile_waits_for_the_switch(self, monkeypatch):
        stats, _, _, refiled = self._run(monkeypatch, [self._misfiled(plex_refile.SINK)])
        assert refiled == [] and stats['refile_pending'] == 1

    def test_sink_albums_are_refiled_when_enabled(self, monkeypatch):
        stats, _, _, refiled = self._run(monkeypatch, [self._misfiled(plex_refile.SINK)], enabled=True)
        assert len(refiled) == 1 and stats['refiled'] == 1

    def test_dry_run_never_refiles(self, monkeypatch):
        stats, _, _, refiled = self._run(monkeypatch, [self._misfiled(plex_refile.SINK)], enabled=True, dry_run=True)
        assert refiled == [] and stats['refile_pending'] == 1

    def test_fingerprint_for_the_tags_refiles(self, monkeypatch):
        _, _, applied, refiled = self._run(monkeypatch, [self._misfiled(plex_refile.UNCLEAR)], side='tags', enabled=True)
        assert len(refiled) == 1 and applied == []

    def test_fingerprint_for_plex_retags_to_plex_artist(self, monkeypatch):
        stats, _, applied, refiled = self._run(monkeypatch, [self._misfiled(plex_refile.UNCLEAR)], side='plex', enabled=True)
        assert refiled == [] and stats['retagged'] == 1
        assert applied == [{'artist': 'Atalop', 'album': 'The Ytuisfimk', 'title': 'z.mp3'}]

    def test_retag_uses_the_primary_artist_of_a_combined_credit(self, monkeypatch):
        m = self._misfiled(plex_refile.UNCLEAR, plex='Okzofq Vawkbad/Wovyip Philharmonic Orchestra/Gehpí Choir', tagged='Lost')
        _, _, applied, _ = self._run(monkeypatch, [m], side='plex')
        assert applied[0]['artist'] == 'Okzofq Vawkbad'

    def test_combined_albums_are_refiled(self, monkeypatch):
        _, _, _, refiled = self._run(monkeypatch, [self._misfiled(plex_refile.COMBINED)], enabled=True)
        assert len(refiled) == 1

    def test_songs_shown_in_another_album_are_refiled_when_enabled(self, monkeypatch):
        mixed = [self._misfiled(plex_refile.MIXED)]
        stats, _, _, refiled = self._run(monkeypatch, [], mixed=mixed)
        assert refiled == [] and stats['refile_pending'] == stats['misfiled'] == 1
        stats, _, _, refiled = self._run(monkeypatch, [], mixed=mixed, enabled=True)
        assert refiled == mixed and stats['refiled'] == 1

    def test_shared_artist_entries_are_separated_when_enabled(self, monkeypatch):
        m = self._misfiled(plex_refile.SHARED)
        entry = plex_refile.SharedEntry('5', 'Atalop', [m], [])
        separated = []
        monkeypatch.setattr(plex_refile, 'separate_artists', lambda section, entries: separated.extend(entries) or
                            {'refiled': [('artist entry', 'KO-LUNE')], 'failed': [], 'restored': {}})
        stats, _, _, refiled = self._run(monkeypatch, [self._misfiled(plex_refile.SINK)], shared=[entry])
        assert separated == refiled == [] and stats['refile_pending'] == 1       # the same songs are counted once
        stats, _, _, _ = self._run(monkeypatch, [], shared=[entry], enabled=True)
        assert separated == [entry] and stats['refiled'] == 1

    def test_undecided_goes_to_manual_fix(self, monkeypatch):
        stats, unresolved, applied, refiled = self._run(monkeypatch, [self._misfiled(plex_refile.UNCLEAR)], side=None)
        assert refiled == applied == [] and stats['unresolved'] == 1
        assert mr.MISFILED in unresolved[0]['reason']


# ── re-filing ───────────────────────────────────────────────────────────────

class RatedTrack(SimpleNamespace):
    def rate(self, value):
        self.userRating = value

    def markPlayed(self):
        self.viewCount = (self.viewCount or 0) + 1

    def editAddedAt(self, value):
        self.addedAt = value


class FakePlaylist(SimpleNamespace):
    def items(self):
        return self.entries

    def addItems(self, items):
        self.entries.extend(items)


class FakeServer:
    """One account's view of the library: its own ratings and playlists."""
    def __init__(self, state, old, new, album, ratings, playlists=()):
        self.state, self.old, self.new, self.album = state, old, new, album
        self.ratings, self._playlists = ratings, list(playlists)
        self.views = {}

    def _view(self, item):
        if item.ratingKey not in self.views:
            rating, plays = self.ratings.get(item.ratingKey, (None, 0))
            self.views[item.ratingKey] = RatedTrack(**{**vars(item), 'userRating': rating, 'viewCount': plays})
        return self.views[item.ratingKey]

    def fetchItems(self, ekey):
        keys = ekey.rsplit('/', 1)[1].split(',')
        pool = [self.new] if self.state['deleted'] else [self.old]
        return [self._view(t) for t in pool if t.ratingKey in keys]

    def fetchItem(self, key):
        if str(key) == self.album.ratingKey:
            if self.state['deleted']:
                raise LookupError(key)
            return self.album
        if str(key) == self.new.parentRatingKey:
            return self.new_album
        raise LookupError(key)

    def playlists(self, playlistType=None):
        return self._playlists


class TestRefile:
    def _setup(self, tmp_path, monkeypatch, fail_on=None):
        music = tmp_path / 'music'
        f = music / 'albums' / 'Svayf Ibabu' / 'Svayf Ibabu' / 'Bufhaam.mp3'
        f.parent.mkdir(parents=True)
        f.write_bytes(b'audio')
        monkeypatch.setenv('MUSIC_BASE_DIR', str(music))
        monkeypatch.setenv('HOST_MUSIC_BASE_PATH', str(tmp_path / 'host'))
        monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
        host_path = str(tmp_path / 'host' / 'music' / 'albums' / 'Svayf Ibabu' / 'Svayf Ibabu' / 'Bufhaam.mp3')
        old = RatedTrack(**vars(_plex_track('44621', '44608', host_path, artist='Juzm Vuqmip')), addedAt='2026-04-16')
        album = SimpleNamespace(**vars(_album('44608', 'Svayf Ibabu', 'Juzm Vuqmip', '130')), addedAt='2026-04-16')
        m = plex_refile.Misfiled(album, [old], 'Juzm Vuqmip', 'Svayf Ibabu', plex_refile.SINK, paths=[str(f)])
        state = {'deleted': False}
        new = RatedTrack(ratingKey='70001', parentRatingKey='70000', title='Bufhaam', userRating=None,
                         viewCount=0, grandparentTitle='Svayf Ibabu', addedAt='2026-10-08',
                         media=[SimpleNamespace(parts=[SimpleNamespace(file=host_path)])])
        admin = FakeServer(state, old, new, album, {'44621': (6.0, 5)})
        mix = FakePlaylist(title='Gym', smart=False, entries=[old])
        user = FakeServer(state, old, new, album, {'44621': (10.0, 0)}, [mix])
        admin.new_album = user.new_album = RatedTrack(ratingKey='70000', addedAt='2026-10-08')
        section = FakeSection([album], [old])
        section._server = admin

        def update(path=None):
            section.calls.append('update')
            if fail_on == 'update' and len(section.calls) == 1:
                raise RuntimeError('Plex unreachable')
            # the first scan sees the file gone; the last sees it back
            assert f.exists() == (section.calls.count('update') > 1)

        def empty_trash():
            section.calls.append('emptyTrash')
            state['deleted'] = True
        section.update, section.emptyTrash = update, empty_trash
        section.searchTracks = lambda: [new] if state['deleted'] else [old]
        monkeypatch.setattr(plex_refile.time, 'sleep', lambda s: None)
        accounts = [('admin', admin), ('bob', user)]
        return SimpleNamespace(section=section, m=m, f=f, admin=admin, user=user, mix=mix, music=music,
                               accounts=accounts)

    def test_file_goes_out_and_back_and_history_is_restored(self, tmp_path, monkeypatch):
        import json
        x = self._setup(tmp_path, monkeypatch)
        report = plex_refile.refile(x.section, [x.m], accounts=x.accounts)
        assert x.section.calls == ['update', 'emptyTrash', 'update']
        assert x.f.exists()
        assert report['refiled'] == [(x.m.label, 'Svayf Ibabu')]
        # every account keeps its own rating
        admin_new, user_new = x.admin.views['70001'], x.user.views['70001']
        assert admin_new.userRating == 6.0 and user_new.userRating == 10.0
        # plays aren't replayed: Plex could only add them as plays made now
        assert admin_new.viewCount == 0
        # the song goes back to its place in its playlists (playlist_keeper), not to their end
        assert [e.ratingKey for e in x.mix.entries] == ['44621']
        moves = json.loads((tmp_path / 'data' / 'moved_songs.json').read_text())
        assert list(moves) == [str(x.f)] and moves[str(x.f)]['to'] == str(x.f)
        # and the album doesn't show up as newly added
        assert admin_new.addedAt == '2026-04-16' and x.admin.new_album.addedAt == '2026-04-16'
        stage = x.music / plex_refile.STAGE_DIRNAME
        assert (stage / '.plexignore').read_text() == '*\n'
        assert not (stage / plex_refile.MANIFEST).exists()

    def test_a_mixed_album_stays_and_its_strays_leave(self, tmp_path, monkeypatch):
        x = self._setup(tmp_path, monkeypatch)
        x.m.verdict = plex_refile.MIXED
        gone = x.admin.fetchItem
        x.admin.fetchItem = lambda key: x.m.album if str(key) == x.m.album.ratingKey else gone(key)
        report = plex_refile.refile(x.section, [x.m], accounts=x.accounts)
        assert report['failed'] == [] and report['refiled'] == [(x.m.label, 'Svayf Ibabu')] and x.f.exists()
        assert json.loads((tmp_path / 'data' / plex_refile.MIXED_TRIED).read_text()) == [str(x.f)]

    def _matched_wrong(self, tmp_path, monkeypatch, joins_anyway=False):
        """A single Plex matched to the album "Tides": every scan joins the
        songs of both, until the single loses that match."""
        music = tmp_path / 'music'
        monkeypatch.setenv('MUSIC_BASE_DIR', str(music))
        monkeypatch.setenv('HOST_MUSIC_BASE_PATH', str(tmp_path / 'host'))
        monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
        files = {}
        for name in ('Lantern/l.mp3', 'Tides/1.mp3', 'Tides/2.mp3'):
            files[name] = music / 'albums' / 'Sora Vale' / name
            files[name].parent.mkdir(parents=True, exist_ok=True)
            files[name].write_bytes(b'audio')
        calls, matched = [], [True]
        tracks = {}

        def track(name, key, album_key, rating=None):
            t = RatedTrack(**vars(_plex_track(key, album_key, str(files[name]), artist='Sora Vale')), addedAt='2026-04-16')
            t.userRating = rating
            tracks[name] = t

        class Single(SimpleNamespace):
            def unmatch(self):
                assert not files['Tides/1.mp3'].exists()         # only while the other songs are out
                calls.append('unmatch')
                matched[0] = False
                tracks['Lantern/l.mp3'].userRating = None         # Plex keeps stars with the match
        single = Single(ratingKey='1', title='Lantern - Single', parentTitle='Sora Vale', parentRatingKey='5',
                        guid='plex://album/tides', addedAt='2026-04-16')
        track('Lantern/l.mp3', '11', '1', 8.0)
        track('Tides/1.mp3', '12', '1', 10.0)
        track('Tides/2.mp3', '13', '1')
        section = FakeSection([single], [])
        section.searchTracks = lambda: list(tracks.values())
        fresh = iter(range(100, 200))

        def update(path=None):
            calls.append('update')
            for name, f in files.items():
                if f.exists() and name not in tracks:
                    track(name, str(next(fresh)), '1' if matched[0] or joins_anyway else '2')

        def empty_trash():
            for name in [n for n, f in files.items() if not f.exists()]:
                tracks.pop(name, None)
        section.update, section.emptyTrash = update, empty_trash

        def item(key):
            if str(key) == '1':
                return single
            if str(key) == '2':
                return RatedTrack(ratingKey='2', addedAt='2026-12-01')
            return next(t for t in tracks.values() if t.ratingKey == str(key))

        def lookup(key):
            try:
                return item(key)
            except StopIteration:
                raise LookupError(key)
        server = SimpleNamespace(fetchItem=lookup, fetchItems=lambda ekey: [
            t for t in tracks.values() if t.ratingKey in ekey.rsplit('/', 1)[1].split(',')])
        section._server = server
        monkeypatch.setattr(plex_refile.time, 'sleep', lambda s: None)
        strays = ['Tides/1.mp3', 'Tides/2.mp3']
        m = plex_refile.Misfiled(single, [tracks[n] for n in strays], 'Sora Vale', 'Sora Vale', plex_refile.MIXED,
                                 paths=[str(files[n]) for n in strays])
        report = plex_refile.refile(section, [m], accounts=[('admin', server)])
        assert all(f.exists() for f in files.values())
        return report, tracks, calls

    def test_songs_plex_joins_again_leave_once_the_wrong_match_is_gone(self, tmp_path, monkeypatch):
        report, tracks, calls = self._matched_wrong(tmp_path, monkeypatch)
        assert {n: t.parentRatingKey for n, t in tracks.items()} == {'Lantern/l.mp3': '1', 'Tides/1.mp3': '2', 'Tides/2.mp3': '2'}
        assert calls == ['update', 'update', 'update', 'unmatch', 'update']
        assert len(report['refiled']) == 1 and report['failed'] == []
        assert tracks['Lantern/l.mp3'].userRating == 8.0 and tracks['Tides/1.mp3'].userRating == 10.0

    def test_plex_joining_them_even_then_is_reported_not_repeated(self, tmp_path, monkeypatch):
        report, _, calls = self._matched_wrong(tmp_path, monkeypatch, joins_anyway=True)
        assert report['refiled'] == [] and [why for _, why in report['failed']] == ['Plex put the songs back in that album']
        assert calls.count('unmatch') == 1

    def test_files_come_back_even_when_plex_fails(self, tmp_path, monkeypatch):
        x = self._setup(tmp_path, monkeypatch, fail_on='update')
        with pytest.raises(RuntimeError):
            plex_refile.refile(x.section, [x.m], accounts=x.accounts)
        assert x.f.exists()

    def test_interrupted_run_is_put_back_next_time(self, tmp_path):
        stage = tmp_path / 'stage'
        staged = stage / 'x' / '0000-000-Bufhaam.mp3'
        staged.parent.mkdir(parents=True)
        staged.write_bytes(b'audio')
        original = tmp_path / 'music' / 'albums' / 'A' / 'B' / 'Bufhaam.mp3'
        (stage / plex_refile.MANIFEST).write_text(json.dumps({str(staged): str(original)}))
        assert plex_refile.restore_staged(str(stage)) == 1
        assert original.exists() and not staged.exists()
        assert not (stage / plex_refile.MANIFEST).exists()
        assert not (stage / 'x').exists()          # emptied batch folder removed

    def test_names_fold_accents_and_split_credits(self):
        assert plex_refile.names('Motjr Huháp') & plex_refile.names('Motjr Huhap')
        assert 'vudpiyusamle' in plex_refile.names('Bakmz G/Vudpi Yusamle')
        assert not plex_refile.names('Juzm Vuqmip') & plex_refile.names('Svayf Ibabu')


# ── where a fixed file is filed ─────────────────────────────────────────────

class TestLibraryRoot:
    def test_song_in_artist_folder_stays_in_its_root(self, tmp_path, monkeypatch):
        music = tmp_path / 'music'
        f = music / 'albums' / 'Laewn Yac for Recoa' / 'Xakwumay.mp3'
        f.parent.mkdir(parents=True)
        f.write_bytes(b'audio')
        monkeypatch.setenv('MUSIC_BASE_DIR', str(music))
        new = fix_metadata._reorganize_file(str(f), {'artist': 'Laewn Yac for Recoa', 'album': 'I Jiiqg You A Kiraz',
                                                     'title': 'Xakwumay'})
        assert new == str(music / 'albums' / 'Laewn Yac for Recoa' / 'I Jiiqg You A Kiraz' / 'Xakwumay.mp3')

    def test_roots(self, tmp_path, monkeypatch):
        music = tmp_path / 'music'
        monkeypatch.setenv('MUSIC_BASE_DIR', str(music))
        assert fix_metadata._library_root_of(str(music / 'albums' / 'A' / 'B' / 'c.mp3')) == str(music / 'albums')
        # One library: a stray file outside every root belongs in albums/
        assert fix_metadata._library_root_of(str(music / 'NURI TEAL' / 'Faoy By Juh' / 'x.mp3')) == str(music / 'albums')
        assert fix_metadata._library_root_of('/elsewhere/a/b/c.mp3') is None


def test_doubled_feat_credit_from_acrcloud_is_dropped():
    from text_repair import dedupe_feat
    assert dedupe_feat('Fall (feat. Mrjexhara Vimece) feat. Mrjexhara Vimece') == 'Fall (feat. Mrjexhara Vimece)'
    assert dedupe_feat('Song (feat. A) feat. B') == 'Song (feat. A) feat. B'
    assert dedupe_feat('Song feat. X') == 'Song feat. X'


def test_collaboration_credit_does_not_become_the_album_artist(monkeypatch):
    tags = {'artist': ['Reopbe Sewmol & Ilica Vusxaq'], 'albumartist': ['Reopbe Sewmol'],
            'album': ['Miscellaneous'], 'title': ['Yyoj I Rimb In Mexa (feat. Ilica Vusxaq)']}
    monkeypatch.setattr('mutagen.File', lambda p, easy=True: tags)
    assert mr.file_tag_meta('/music/x.flac')['artist'] == 'Reopbe Sewmol'
    tags.update(artist=['Reopbe Sewmol Feat. Garibv Xebr'], albumartist=['Someone Else'])
    assert mr.file_tag_meta('/music/x.flac')['artist'] == 'Reopbe Sewmol'
    tags.update(artist=['Svayf Ibabu'], albumartist=['Svayf Ibabu'])
    assert mr.file_tag_meta('/music/x.flac')['artist'] == 'Svayf Ibabu'


# ── songs Plex filed under an invented artist ───────────────────────────────

class TestPlaceholderArtists:
    def _run(self, monkeypatch, resolved=None):
        t = _plex_track('11', '1', '/music/albums/Unknown/Rain/Unknown Rain.mp3')
        m = plex_refile.Misfiled(_album('1', 'Unknown ♫Rain♫', 'Tnilei Odfuqd', '5'), [t], 'Tnilei Odfuqd', 'Unknown',
                                 verdict=plex_refile.PLACEHOLDER, paths=['/music/albums/Unknown/Rain/Unknown Rain.mp3'])
        monkeypatch.setattr(plex_refile, 'find_misfiled', lambda section: [m])
        monkeypatch.setattr(plex_refile, 'find_mixed', lambda section: [])
        monkeypatch.setattr(plex_refile, 'find_shared_artists', lambda section: [])
        monkeypatch.setattr(plex_refile, 'restore_staged', lambda root=None: 0)
        monkeypatch.setattr(fix_metadata, '_file_path', lambda t: '/music/albums/Unknown/Rain/Unknown Rain.mp3')
        monkeypatch.setattr(mr, 'known_meta', lambda t, p: {'artist': '', 'album': 'Unknown ♫Rain♫', 'title': ''})
        monkeypatch.setattr(mr, 'resolve', lambda p, meta: (resolved, 'audio fingerprint') if resolved else (None, ''))
        applied = []
        monkeypatch.setattr(mr, 'apply_fix', lambda t, fp, meta: applied.append(meta) or True)
        stats, unresolved = mr.repair_misfiled(object(), set(), budget=5)
        return stats, unresolved, applied

    def test_identified_song_gets_its_real_artist(self, monkeypatch):
        answer = {'artist': 'Rain Sounds', 'album': 'Sleep', 'title': 'Rain'}
        stats, unresolved, applied = self._run(monkeypatch, resolved=answer)
        assert applied == [answer] and unresolved == []

    def test_unidentified_song_is_parked_not_left_under_plexs_artist(self, monkeypatch):
        stats, unresolved, applied = self._run(monkeypatch)
        assert applied == [{'artist': 'Unidentified', 'album': 'Unknown ♫Rain♫', 'title': 'Unknown Rain'}]
        assert stats['parked'] == 1 and 'Tnilei Odfuqd' in unresolved[0]['reason']

    def test_parked_songs_are_still_unknown(self):
        assert not mr.artist_known('Unidentified')

    def test_plex_artist_is_no_evidence_when_the_file_names_nobody(self, mp3):
        from mutagen.easyid3 import EasyID3
        tags = EasyID3()
        tags.update({'artist': 'Unknown', 'album': 'REMB XUSSJU QBUVZ VS TAHYD'})
        tags.save(str(mp3))
        plex = SimpleNamespace(title='', parentTitle='REMB XUSSJU QBUVZ VS TAHYD', grandparentTitle='Tnilei Odfuqd',
                               originalTitle='', parentGuid='local://69511')
        assert mr.known_meta(plex, str(mp3))['artist'] == ''
        plex.parentGuid = 'plex://album/abc'
        assert mr.known_meta(plex, str(mp3))['artist'] == 'Tnilei Odfuqd'


def test_admin_is_recognised_by_username_not_only_email(monkeypatch):
    """The server reports the admin by email; the mapping says "alice".
    The admin must not be treated as a Home user (Plex: "not found")."""
    import plex_auth
    import users
    minted = []
    server = SimpleNamespace(myPlexUsername='admin@example.com', _baseurl='http://plex')
    monkeypatch.setattr(plex_auth, 'admin_account', lambda: SimpleNamespace(
        username='alice', title='alice', email='admin@example.com'))
    monkeypatch.setattr(users, 'load_wizarr_mapping', lambda: {'alice_d': 'alice', 'bob_d': 'bob'})
    monkeypatch.setattr(plex_auth, 'home_user_token', lambda url, name: minted.append(name) or None)
    accounts = plex_refile.accounts_for(server)
    assert minted == ['bob']
    assert [name for name, _ in accounts] == ['admin']


def test_plex_s_own_spelling_of_an_act_is_not_misfiled():
    tags = {'artist': 'Lakeside Philharmonic', 'albumartist': 'Lakeside Philharmonic'}
    assert plex_refile.classify('Lakesider Philharmoniker', tags) is None
    assert plex_refile.classify('Famous Cellist', {'artist': 'A Composer'}) == plex_refile.UNCLEAR
