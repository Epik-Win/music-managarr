import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import pytest

import metadata_repair as mr

_REAL_ASK_LOCAL_AI = mr.ask_local_ai


@pytest.fixture(autouse=True)
def _no_local_ai(monkeypatch):
    """Unit tests stay offline; AI behaviour is tested explicitly below."""
    monkeypatch.setattr(mr, 'ask_local_ai', lambda system, prompt: None)


def track(key='1', title='Song', album='Album', album_artist='Artist', track_artist=''):
    return SimpleNamespace(
        ratingKey=key, title=title, parentTitle=album,
        grandparentTitle=album_artist, originalTitle=track_artist,
        parentThumb='/library/metadata/1/thumb',
    )


class TestNeedsRepair:
    def test_complete_track_is_fine(self):
        assert mr.needs_repair(track()) is None

    def test_unknown_album(self):
        assert mr.needs_repair(track(album='[Unknown Album]')) == 'unknown album'
        assert mr.needs_repair(track(album='')) == 'unknown album'

    def test_unknown_artist(self):
        assert mr.needs_repair(track(album_artist='[Unknown Artist]')) == 'unknown artist'

    def test_various_artists_without_track_artist(self):
        assert mr.needs_repair(track(album_artist='Various Artists')) == 'Various Artists album with no track artist'

    def test_unknown_title(self):
        assert mr.needs_repair(track(title='Unknown Title')) == 'unknown title'
        assert mr.track_meta(track(title='Unknown Title'))['title'] == ''

    def test_real_compilation_is_left_alone(self):
        # A genuine compilation: album artist is Various Artists but every
        # track carries its own artist, so nothing is missing.
        assert mr.needs_repair(track(album_artist='Various Artists', track_artist='Vezm Jinb')) is None

    def test_track_artist_covers_missing_album_artist(self):
        assert mr.needs_repair(track(album_artist='', track_artist='Vezm Jinb')) is None


class TestLidarrResolution:
    def test_recovers_artist_from_known_album(self, monkeypatch):
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [
            {'artist': 'The Jqijny Doj', 'album': 'Love Laewn Ijjeyzaporh'},
        ])
        meta = {'artist': '', 'album': 'Love Laewn Ijjeyzaporh', 'title': 'Jqaffbtas'}
        assert mr.resolve_with_lidarr(meta) == {
            'artist': 'The Jqijny Doj', 'album': 'Love Laewn Ijjeyzaporh', 'title': 'Jqaffbtas',
        }

    def test_rejects_loose_catalogue_matches(self, monkeypatch):
        # Lidarr's search can return "Salt & Ember" by Velmor Ridge for
        # "Love Laewn Ijjeyzaporh"; that must not be accepted.
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [
            {'artist': 'Velmor Ridge', 'album': 'Salt & Ember'},
        ])
        meta = {'artist': '', 'album': 'Love Laewn Ijjeyzaporh', 'title': 'Jqaffbtas'}
        assert mr.resolve_with_lidarr(meta) is None

    def test_ambiguous_album_title_is_left_to_fingerprinting(self, monkeypatch):
        # Lidarr's search: "The Yiukb" is an album by nine artists and "HQYC
        # EFSEPO" by two. Taking the first hit would tag Xafzzozulo's "Xuk't
        # Sick Iw" as Utew Suxtvosxuwb.
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [
            {'artist': 'Utew Suxtvosxuwb', 'album': 'The Yiukb'},
            {'artist': 'Xafzzozulo & Hqem Xepap', 'album': 'The Yiukb'},
        ])
        meta = {'artist': '', 'album': 'The Yiukb', 'title': "Xuk't Sick Iw"}
        assert mr.resolve_with_lidarr(meta) is None

    def test_same_artist_listed_twice_is_not_ambiguous(self, monkeypatch):
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [
            {'artist': 'The Jqijny Doj', 'album': 'Love Laewn Ijjeyzaporh'},
            {'artist': 'The Jqijny Doj', 'album': 'Love Laewn Ijjeyzaporh (Deluxe)'},
        ])
        meta = {'artist': '', 'album': 'Love Laewn Ijjeyzaporh', 'title': 'Jqaffbtas'}
        assert mr.resolve_with_lidarr(meta)['artist'] == 'The Jqijny Doj'

    def test_known_artist_must_match_too(self, monkeypatch):
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [
            {'artist': 'Someone Else', 'album': 'Love Laewn Ijjeyzaporh'},
        ])
        meta = {'artist': 'The Jqijny Doj', 'album': 'Love Laewn Ijjeyzaporh', 'title': 'Jqaffbtas'}
        assert mr.resolve_with_lidarr(meta) is None

    def test_no_album_guess_from_title_alone(self, monkeypatch):
        # A release named after the song is usually the single; that guess is
        # left to pick_album() as a last resort, after fingerprinting.
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [{'artist': 'Padknsec', 'album': 'Amber'}])
        assert mr.resolve_with_lidarr({'artist': 'Padknsec', 'album': '', 'title': 'Amber'}) is None

    def test_nothing_to_search_with(self, monkeypatch):
        calls = []
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: calls.append(term) or [])
        assert mr.resolve_with_lidarr({'artist': '', 'album': '', 'title': 'Track 01'}) is None


class TestResolveOrder:
    def test_lidarr_first_skips_fingerprinting(self, monkeypatch):
        monkeypatch.setattr(mr, 'resolve_with_lidarr', lambda meta: {'artist': 'A', 'album': 'B', 'title': 'C'})
        monkeypatch.setattr(mr, 'resolve_with_audio_id', lambda fp, meta: (_ for _ in ()).throw(AssertionError('not reached')))
        assert mr.resolve('/x.mp3', {}) == ({'artist': 'A', 'album': 'B', 'title': 'C'}, 'lidarr')

    def test_falls_back_to_fingerprinting(self, monkeypatch):
        monkeypatch.setattr(mr, 'resolve_with_lidarr', lambda meta: None)
        monkeypatch.setattr(mr, 'resolve_with_audio_id', lambda fp, meta: {'artist': 'A', 'album': 'B', 'title': 'C'})
        assert mr.resolve('/x.mp3', {})[1] == 'audio fingerprint'

    def test_unresolved_when_both_fail(self, monkeypatch):
        monkeypatch.setattr(mr, 'resolve_with_lidarr', lambda meta: None)
        monkeypatch.setattr(mr, 'resolve_with_audio_id', lambda fp, meta: None)
        assert mr.resolve('/x.mp3', {}) == (None, '')

    def test_fingerprint_without_album_asks_lidarr_for_it(self, monkeypatch):
        import audio_id
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [])
        monkeypatch.setattr(
            audio_id, 'identify_track_by_audio_with_alternatives',
            lambda fp: ({'artist': 'Vezm Jinb', 'title': 'Uqa Fafa Muhu', 'album': ''}, None),
        )
        monkeypatch.setattr(mr, 'lidarr_album_for_track', lambda artist, title: 'Discovery')
        resolved = mr.resolve_with_audio_id('/x.mp3', {'artist': '', 'album': '', 'title': ''})
        assert resolved == {'artist': 'Vezm Jinb', 'title': 'Uqa Fafa Muhu', 'album': 'Discovery'}

    def test_partial_fingerprint_is_not_applied(self, monkeypatch):
        import audio_id
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [])
        monkeypatch.setattr(
            audio_id, 'identify_track_by_audio_with_alternatives',
            lambda fp: ({'artist': 'Vezm Jinb', 'title': 'Uqa Fafa Muhu', 'album': ''}, None),
        )
        monkeypatch.setattr(mr, 'lidarr_album_for_track', lambda artist, title: None)
        assert mr.resolve_with_audio_id('/x.mp3', {'artist': '', 'album': '', 'title': ''}) is None


class TestLibraryScan:
    def _section(self, albums):
        return SimpleNamespace(albums=lambda: albums)

    def _album(self, title, artist, tracks):
        return SimpleNamespace(title=title, parentTitle=artist, thumb='/library/metadata/1/thumb', tracks=lambda: tracks)

    def test_only_suspect_albums_and_missing_tracks_are_candidates(self):
        good = self._album('Discovery', 'Vezm Jinb', [track('1', album='Discovery', album_artist='Vezm Jinb')])
        comp = self._album('Hits', 'Various Artists', [
            track('2', album='Hits', album_artist='Various Artists', track_artist='Real Artist'),
            track('3', album='Hits', album_artist='Various Artists'),
        ])
        unknown = self._album('[Unknown Album]', 'Someone', [track('4', album='[Unknown Album]', album_artist='Someone')])
        found = mr.find_candidates(self._section([good, comp, unknown]), skip_keys=set(), limit=10)
        assert [(t.ratingKey, reason) for t, reason in found] == [
            ('3', 'Various Artists album with no track artist'),
            ('4', 'unknown album'),
        ]

    def test_skip_keys_and_limit(self):
        tracks = [track(str(i), album='[Unknown Album]') for i in range(5)]
        album = self._album('[Unknown Album]', 'X', tracks)
        found = mr.find_candidates(self._section([album]), skip_keys={'0', '1'}, limit=2)
        assert [t.ratingKey for t, _ in found] == ['2', '3']

    def test_repair_library_fixes_or_escalates(self, monkeypatch):
        import fix_metadata
        fixable = track('10', title='Jqaffbtas', album='Love Laewn Ijjeyzaporh', album_artist='[Unknown Artist]')
        hopeless = track('11', title='Track 01', album='[Unknown Album]', album_artist='[Unknown Artist]')
        missing = track('12', title='Gone', album='[Unknown Album]', album_artist='X')
        monkeypatch.setattr(mr, 'find_candidates', lambda s, k, l: [
            (fixable, 'unknown artist'), (hopeless, 'unknown album'), (missing, 'unknown album'),
        ])
        monkeypatch.setattr(fix_metadata, '_file_path', lambda t: None if t is missing else f'/music/{t.ratingKey}.mp3')
        monkeypatch.setattr(mr, 'resolve', lambda fp, meta: (
            ({'artist': 'The Jqijny Doj', 'album': meta['album'], 'title': meta['title']}, 'lidarr')
            if meta['album'] else (None, '')
        ))
        applied = []
        monkeypatch.setattr(mr, 'apply_fix', lambda t, fp, meta: applied.append((t.ratingKey, meta['artist'])) or True)

        stats, unresolved = mr.repair_library(section=None, skip_keys=set(), limit=10)

        # A Plex entry whose file is gone is stale (the file was just moved),
        # so it is skipped rather than handed to the admin.
        assert stats == {'found': 3, 'fixed': 1, 'unresolved': 1}
        # The hopeless track is escalated, and parked under "Unidentified" so
        # Plex stops filing it under some unrelated artist.
        assert applied == [('10', 'The Jqijny Doj'), ('11', 'Unidentified')]
        assert [u['rating_key'] for u in unresolved] == ['11']
        assert 'not found by Lidarr or audio fingerprinting' in unresolved[0]['reason']
        assert all(u['source'] == 'library scan' for u in unresolved)

    def test_lidarr_outage_is_retried_not_escalated(self, monkeypatch):
        import fix_metadata
        t = track('20', title='Your Alniqhail Hheama', album='[Unknown Album]', album_artist='Wavo Reinqa')
        monkeypatch.setattr(mr, 'find_candidates', lambda s, k, l: [(t, 'unknown album')])
        monkeypatch.setattr(fix_metadata, '_file_path', lambda t: '/music/x.mp3')
        monkeypatch.setattr(mr, 'file_tag_meta', lambda p: {})

        def resolve_during_outage(fp, meta):
            mr._service_errors += 1
            return None, ''

        monkeypatch.setattr(mr, 'resolve', resolve_during_outage)
        stats, unresolved = mr.repair_library(section=None, skip_keys=set(), limit=10)
        assert unresolved == [] and stats['unresolved'] == 0


class TestFolderHints:
    def test_folders_fill_unknown_fields(self):
        meta = {'artist': '', 'album': '', 'title': 'SHADOWS'}
        hinted = mr.folder_hints('/music/albums/Naft Yasjeq/HQYC EFSEPO/SHADOWS.mp3', meta)
        assert hinted == {'artist': 'Naft Yasjeq', 'album': 'HQYC EFSEPO', 'title': 'SHADOWS'}

    def test_noise_folders_are_ignored(self):
        meta = {'artist': '', 'album': '', 'title': 'Love And The Nubvog'}
        assert mr.folder_hints('/music/albums/music/Unknown/Love And The Nubvog.mp3', meta) is None

    def test_known_fields_are_not_overridden(self):
        meta = {'artist': 'Wavo Reinqa', 'album': 'Nein & Badaim', 'title': 'Pahd, Jujg'}
        assert mr.folder_hints('/music/albums/Other/Folder/x.mp3', meta) is None

    def test_hint_must_be_confirmed_by_lidarr(self, monkeypatch):
        seen = []
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: seen.append(term) or [])
        monkeypatch.setattr(mr, 'resolve_with_audio_id', lambda fp, meta: None)
        resolved, source = mr.resolve('/music/albums/Some Artist/Some Album/x.mp3',
                                      {'artist': '', 'album': '', 'title': 'x'})
        assert (resolved, source) == (None, '')
        assert seen == ['Some Artist Some Album']

    def test_confirmed_hint_resolves(self, monkeypatch):
        # Lidarr confirms the folder album; the known artist spelling is kept.
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [{'artist': 'M*A*S*T', 'album': 'Teeabq Jeuhjg'}]
                            if term == 'M.A.S.T Teeabq Jeuhjg' else [])
        resolved, source = mr.resolve('/music/albums/M.A.S.T/Teeabq Jeuhjg/Afurcubo Wuze.mp3',
                                      {'artist': 'M.A.S.T', 'album': '', 'title': 'Afurcubo Wuze'})
        assert source == 'lidarr (folder names)'
        assert resolved == {'artist': 'M.A.S.T', 'album': 'Teeabq Jeuhjg', 'title': 'Afurcubo Wuze'}


class TestFilePathFallback:
    def _track(self, path, seconds=206):
        part = SimpleNamespace(file=path)
        return SimpleNamespace(media=[SimpleNamespace(parts=[part])], duration=seconds * 1000)

    def test_renamed_file_found_when_alone_in_folder(self, tmp_path, monkeypatch):
        import fix_metadata
        monkeypatch.setattr(fix_metadata, 'convert_host_path_to_container_path', lambda p: p)
        monkeypatch.setattr(mr, 'audio_duration', lambda p: 206.4)
        (tmp_path / 'renamed.mp3').write_bytes(b'')
        assert fix_metadata._file_path(self._track(str(tmp_path / 'old.mp3'))) == str(tmp_path / 'renamed.mp3')

    def test_a_different_song_left_alone_in_the_folder_is_not_it(self, tmp_path, monkeypatch):
        # "Vwel Up (Caut Version)" (206 s) moved out; "Nbem Me the Virag"
        # (227 s) is all that's left in the soundtrack folder.
        import fix_metadata
        monkeypatch.setattr(fix_metadata, 'convert_host_path_to_container_path', lambda p: p)
        monkeypatch.setattr(mr, 'audio_duration', lambda p: 227.0)
        (tmp_path / 'Nbem Me the Virag.mp3').write_bytes(b'')
        assert fix_metadata._file_path(self._track(str(tmp_path / 'Vwel Up (Caut Version).mp3'))) is None

    def test_no_guessing_between_several_songs(self, tmp_path, monkeypatch):
        # Picking one of several songs could write this track's tags onto a
        # different song.
        import fix_metadata
        monkeypatch.setattr(fix_metadata, 'convert_host_path_to_container_path', lambda p: p)
        (tmp_path / 'a.mp3').write_bytes(b'')
        (tmp_path / 'b.mp3').write_bytes(b'')
        assert fix_metadata._file_path(self._track(str(tmp_path / 'old.mp3'))) is None


class TestFillOnlyAndAgreement:
    """Fingerprint answers only fill what is unknown: they never replace
    known-correct artists or titles, nor fragment artist folders."""

    def _fingerprint(self, monkeypatch, *answers, lidarr_album=None):
        import audio_id
        monkeypatch.setattr(audio_id, 'identify_track_by_audio_with_alternatives', lambda fp: answers)
        monkeypatch.setattr(mr, 'lidarr_album_for_track', lambda artist, title: lidarr_album)
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [])

    def test_disagreeing_service_is_never_used(self, monkeypatch):
        # ACRCloud matched a different song; Shazam agreed with the tags but
        # had no album, and Lidarr has none either -> Manual Fix, not a guess.
        self._fingerprint(
            monkeypatch,
            {'artist': 'Sjuxwèqi Kiexek', 'title': 'Socpq Mexa(R)', 'album': 'Socpq Mexa(R)'},
            {'artist': 'Tulapi Nuyato', 'title': 'Moonlight Sonata', 'album': ''},
        )
        meta = {'artist': 'Tulapi Nuyato', 'album': '', 'title': 'Moonlight Sonata'}
        assert mr.resolve_with_audio_id('/x.mp3', meta) is None

    def test_second_service_used_when_it_agrees(self, monkeypatch):
        self._fingerprint(
            monkeypatch,
            {'artist': 'Niiqdic', 'title': 'Swept', 'album': 'Swept EP'},
            {'artist': 'Viwyp of Havelyeh', 'title': 'Zasuhpw (Exthazey Edit) [Extended Mix]', 'album': 'Finally'},
        )
        meta = {'artist': 'Viwyp of Havelyeh', 'album': '', 'title': 'Zasuhpw (Exthazey Edit) [Extended Mix]'}
        assert mr.resolve_with_audio_id('/x.mp3', meta) == {
            'artist': 'Viwyp of Havelyeh', 'album': 'Finally', 'title': 'Zasuhpw (Exthazey Edit) [Extended Mix]',
        }

    def test_different_title_is_rejected(self, monkeypatch):
        self._fingerprint(monkeypatch, {'artist': 'Wavo Reinqa', 'title': 'Bguesw and Fseseyedeepv', 'album': 'Nein & Badaim'})
        meta = {'artist': 'Wavo Reinqa', 'album': '', 'title': 'Failure'}
        assert mr.resolve_with_audio_id('/x.mp3', meta) is None

    def test_known_album_and_title_are_kept(self, monkeypatch):
        # Only the missing artist is filled; the single's album name from the
        # fingerprint must not replace the known album.
        self._fingerprint(monkeypatch, {'artist': 'Naft Yasjeq/WULADEU', 'title': 'SHADOWS', 'album': 'SHADOWS'})
        meta = {'artist': '', 'album': 'HQYC EFSEPO', 'title': 'SHADOWS'}
        assert mr.resolve_with_audio_id('/x.mp3', meta) == {'artist': 'Naft Yasjeq', 'album': 'HQYC EFSEPO', 'title': 'SHADOWS'}

    def test_feat_credit_in_answer_title_still_agrees(self, monkeypatch):
        self._fingerprint(monkeypatch, {'artist': 'V.O., Qeeyb Hto, Qeeyb Hto', 'title': "RAO BC'EP BOYAL (feat. Qeeyb Hto)", 'album': 'PAHD THE VIWY'})
        meta = {'artist': 'V.O.', 'album': '', 'title': "RAO BC'EP BOYAL"}
        assert mr.resolve_with_audio_id('/x.mp3', meta) == {'artist': 'V.O.', 'album': 'PAHD THE VIWY', 'title': "RAO BC'EP BOYAL"}

    def test_lidarr_cannot_rename_a_known_artist(self, monkeypatch):
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [{'artist': 'M*A*S*T', 'album': 'Teeabq Jeuhjg'}]
                            if term == 'M.A.S.T Teeabq Jeuhjg' else [])
        resolved, _ = mr.resolve('/music/albums/M.A.S.T/Teeabq Jeuhjg/x.mp3',
                                 {'artist': 'M.A.S.T', 'album': '', 'title': 'Afurcubo Wuze'})
        assert resolved['artist'] == 'M.A.S.T'

    def test_primary_artist(self):
        assert mr.primary_artist('V.O., Qeeyb Hto, Qeeyb Hto') == 'V.O.'
        assert mr.primary_artist('Xafzzozulo & Hqem Xepap, Duq Vepqij') == 'Xafzzozulo & Hqem Xepap'
        assert mr.primary_artist('Naft Yasjeq/WULADEU') == 'Naft Yasjeq'
        assert mr.primary_artist('M.A.S.T feat. Nuri T') == 'M.A.S.T'
        assert mr.primary_artist('Mira & Sol') == 'Mira & Sol'


def test_repair_library_dry_run_never_applies(monkeypatch):
    import fix_metadata
    t = track('1', album='[Unknown Album]')
    monkeypatch.setattr(mr, 'find_candidates', lambda s, k, l: [(t, 'unknown album')])
    monkeypatch.setattr(fix_metadata, '_file_path', lambda tr: '/x.mp3')
    monkeypatch.setattr(mr, 'resolve', lambda fp, meta: ({'artist': 'Artist', 'album': 'A', 'title': 'Song'}, 'lidarr'))
    monkeypatch.setattr(mr, 'apply_fix', lambda *a: (_ for _ in ()).throw(AssertionError('must not write')))
    stats, unresolved = mr.repair_library(None, set(), 10, dry_run=True)
    assert stats['fixed'] == 1 and unresolved == []



class TestPickAlbum:
    """Album choice, from the read-only evaluation against known songs."""

    def _catalogue(self, monkeypatch, owned, single=None):
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: owned)
        monkeypatch.setattr(mr, 'lidarr_album_for_track', lambda artist, title: single)

    def test_album_over_same_named_single(self, monkeypatch):
        # Atalop – Velwaal Me belongs on The Atalop Show, as the fingerprint
        # says, not on the single.
        self._catalogue(monkeypatch, [{'artist': 'Atalop', 'album': 'The Atalop Show'}], single='Velwaal Me')
        assert mr.pick_album('Atalop', 'Velwaal Me',
                             ['The Atalop Show', 'Promo Only: Mainstream Radio, June 2002']) == 'The Atalop Show'

    def test_compilation_not_owned_by_artist_is_dropped(self, monkeypatch):
        # A compilation answer ("2031 Award Nominees" for Abare – Bihtejx in the Teef).
        self._catalogue(monkeypatch, [], single='Bihtejx in the Teef')
        assert mr.pick_album('Abare', 'Bihtejx in the Teef', ['2031 Award Nominees']) == 'Bihtejx in the Teef'

    def test_lidarr_confirmed_album_wins(self, monkeypatch):
        self._catalogue(monkeypatch, [{'artist': 'Abare', 'album': '21'}])
        assert mr.pick_album('Abare', 'Bihtejx in the Teef', ['Bihtejx in the Teef', '21']) == '21'

    def test_unconfirmed_real_album_beats_single(self, monkeypatch):
        self._catalogue(monkeypatch, [], single='Dreams')
        assert mr.pick_album('Kyoizvuin Mub', 'Dreams', ['Picualn (Super Deluxe)']) == 'Picualn (Super Deluxe)'

    def test_nothing_usable_falls_back_to_single_then_none(self, monkeypatch):
        self._catalogue(monkeypatch, [], single='Amber')
        assert mr.pick_album('Padknsec', 'Amber', []) == 'Amber'
        self._catalogue(monkeypatch, [], single=None)
        assert mr.pick_album('Padknsec', 'Amber', ['']) is None


def test_first_services_compilation_album_is_not_taken_directly(monkeypatch):
    # Vezm Jinb – Uqa Fafa Muhu must not get "[Hits of the '00s]": the first
    # answer's album goes through pick_album too.
    import audio_id
    monkeypatch.setattr(audio_id, 'identify_track_by_audio_with_alternatives', lambda fp: (
        {'artist': 'Vezm Jinb', 'title': 'Uqa Fafa Muhu', 'album': "Hits of the '00s"},
        {'artist': 'Vezm Jinb', 'title': 'Uqa Fafa Muhu', 'album': 'Discovery'},
    ))
    monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [])
    monkeypatch.setattr(mr, 'lidarr_album_for_track', lambda a, t: None)
    got = mr.resolve_with_audio_id('/x.mp3', {'artist': 'Vezm Jinb', 'album': '', 'title': 'Uqa Fafa Muhu'})
    assert got['album'] == 'Discovery'


def test_common_artist_is_order_independent():
    # SHADOWS is "Naft Yasjeq" whichever fingerprint service answers first
    # ("Naft Yasjeq" or "Naft Yasjeq & WULADEU").
    assert mr.common_artist(['Naft Yasjeq', 'Naft Yasjeq & WULADEU']) == 'Naft Yasjeq'
    assert mr.common_artist(['Naft Yasjeq & WULADEU', 'Naft Yasjeq']) == 'Naft Yasjeq'
    assert mr.common_artist(['Xafzzozulo & Hqem Xepap', 'Xafzzozulo & Hqem Xepap']) == 'Xafzzozulo & Hqem Xepap'
    assert mr.common_artist(['Abare', 'Someone Else']) == 'Abare'


def test_album_owner_keeps_album_under_its_artist(monkeypatch):
    monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [
        {'artist': 'BNduspe', 'album': 'Hqyc.Escape'},
        {'artist': 'Naft Yasjeq', 'album': 'HQYC EFSEPO'},
    ])
    assert mr.album_owner('HQYC EFSEPO', 'Naft Yasjeq & WULADEU') == 'Naft Yasjeq'
    # An owner who isn't part of the credit is never used.
    assert mr.album_owner('HQYC EFSEPO', 'Someone Else') is None



def test_whole_word_artist_matching():
    # Lidarr lists The Jubdefo Wvobeot under "Ye", which must not match
    # inside "Laqvi Pomn" as a substring.
    assert mr.name_within('Naft Yasjeq', 'Naft Yasjeq & WULADEU')
    assert not mr.name_within('Ye', 'Laqvi Pomn')
    assert mr.album_owner.__doc__


def test_album_owner_ignores_substring_names(monkeypatch):
    monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [{'artist': 'Ye', 'album': 'The Jubdefo Wvobeot'}])
    assert mr.album_owner('The Jubdefo Wvobeot', 'Laqvi Pomn') is None


class TestLocalAIAlbum:
    """The AI only chooses among albums fingerprinting returned for the audio."""

    def _no_lidarr(self, monkeypatch):
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [])
        monkeypatch.setattr(mr, 'lidarr_album_for_track', lambda a, t: None)

    def test_ai_picks_among_the_options(self, monkeypatch):
        self._no_lidarr(monkeypatch)
        monkeypatch.setattr(mr, 'ask_local_ai', lambda s, p: {'album': 'Picualn', 'confident': True})
        assert mr.pick_album('Kyoizvuin Mub', 'Dreams', ['Dreams', 'Picualn']) == 'Picualn'

    def test_ai_cannot_introduce_its_own_album(self, monkeypatch):
        # A model can answer that "J&K" is on "Tides" (it's on "Embers").
        self._no_lidarr(monkeypatch)
        monkeypatch.setattr(mr, 'ask_local_ai', lambda s, p: {'album': 'Tides', 'confident': True})
        assert mr.pick_album('Fivosco', 'J&K', ['J&K - EP', 'J&K']) == 'J&K - EP'

    def test_unsure_ai_is_ignored(self, monkeypatch):
        self._no_lidarr(monkeypatch)
        monkeypatch.setattr(mr, 'ask_local_ai', lambda s, p: {'album': 'Picualn', 'confident': False})
        assert mr.pick_album('Kyoizvuin Mub', 'Dreams', ['Dreams', 'Picualn']) == 'Picualn'  # rules: album over single

    def test_ai_not_asked_when_rules_are_sure_or_no_choice(self, monkeypatch):
        monkeypatch.setattr(mr, 'ask_local_ai', lambda s, p: (_ for _ in ()).throw(AssertionError('not asked')))
        monkeypatch.setattr(mr, 'lidarr_lookup', lambda term: [{'artist': 'Abare', 'album': '21'}])
        assert mr.pick_album('Abare', 'Bihtejx in the Teef', ['21', 'Bihtejx in the Teef']) == '21'
        self._no_lidarr(monkeypatch)
        assert mr.pick_album('Padknsec', 'Amber', ['Windmills']) == 'Windmills'

    def test_ai_down_changes_nothing(self, monkeypatch):
        monkeypatch.setenv('LOCAL_AI_API_BASE', 'http://127.0.0.1:9/v1')
        monkeypatch.setenv('LOCAL_AI_MODEL', 'x')

        def down(*a, **k):
            raise mr.requests.ConnectionError('down')

        monkeypatch.setattr(mr.requests, 'post', down)
        assert _REAL_ASK_LOCAL_AI('system', 'prompt') is None



class TestKnownMetadataComesFromTheFile:
    """Plex files an untagged-album track into a nameless album owned by some
    unrelated artist; that artist must not be treated as known."""

    def test_file_tags_beat_plexs_album_artist(self, monkeypatch):
        t = track('64831', title='Unknown Title', album='[Unknown Album]', album_artist='Juzm Vuqmip')
        monkeypatch.setattr(mr, 'file_tag_meta', lambda p: {'artist': 'Nxacegih Cuaq', 'album': '', 'title': ''})
        monkeypatch.setattr(mr, 'file_artist_tag', lambda p: 'Nxacegih Cuaq')   # a readable file
        meta = mr.known_meta(t, '/music/albums/Nxacegih Cuaq/Jiiqg to Wavg (1989)/Qearutf Saomx.mp3')
        # No title tag: the file name supplies it.
        assert meta == {'artist': 'Nxacegih Cuaq', 'album': '', 'title': 'Qearutf Saomx'}

    def test_plex_album_artist_ignored_when_album_unknown_and_file_untagged(self, monkeypatch):
        t = track('41949', title='', album='[Unknown Album]', album_artist='Qqlee Pucz Chaqi')
        monkeypatch.setattr(mr, 'file_tag_meta', lambda p: {})
        assert mr.known_meta(t, '/music/x.mp3')['artist'] == ''

    def test_plex_album_artist_used_when_album_is_known(self, monkeypatch):
        t = track('5', title='Jqaffbtas', album='Love Laewn Ijjeyzaporh', album_artist='The Jqijny Doj')
        monkeypatch.setattr(mr, 'file_tag_meta', lambda p: {})
        assert mr.known_meta(t, '/music/x.mp3')['artist'] == 'The Jqijny Doj'


class TestCollaborationCredits:
    def test_one_credited_artist_agrees(self):
        assert mr.artists_agree('Jit Qise', 'Jit Qise & Atalop')
        assert mr.artists_agree('Xafzzozulo', 'Xafzzozulo & Hqem Xepap')
        assert mr.artists_agree('DOQAQ G', 'DOQAQ G, Hjaju')
        assert mr.artists_agree('Siub', 'Siub feat. Hjaju')

    def test_different_artists_still_disagree(self):
        assert not mr.artists_agree('Juzm Vuqmip', 'Nxacegih Cuaq')
        assert not mr.artists_agree('Viwyp of Havelyeh', 'Niiqdic')

    def test_credited_artists_split(self):
        assert mr.credited_artists('Jit Qise & Atalop') == ['Jit Qise', 'Atalop']
        assert mr.credited_artists('Qpduh x Yiwo Iqgaz') == ['Qpduh', 'Yiwo Iqgaz']


class TestMusicBrainzLengthMatch:
    def _search(self, recordings):
        import types
        fake = types.SimpleNamespace(set_useragent=lambda *a: None,
                                     search_recordings=lambda **k: {'recording-list': recordings})
        return fake

    def test_album_from_recording_of_the_same_length(self, monkeypatch):
        import sys
        monkeypatch.setitem(sys.modules, 'musicbrainzngs', self._search([
            {'title': 'Failure', 'artist-credit-phrase': 'Wavo Reinqa', 'length': '139000',
             'release-list': [{'title': 'Chi-Town Guevara'}]},
            {'title': 'Failure', 'artist-credit-phrase': 'Wavo Reinqa', 'length': '297000',
             'release-list': [{'title': 'Fahrenheit 1/15, Part 1: The Qdehc Is Ovidx Us'}]},
        ]))
        monkeypatch.setattr(mr, 'audio_duration', lambda p: 297.4)
        monkeypatch.setattr(mr, 'lidarr_confirms_album', lambda a, b: False)
        monkeypatch.setattr(mr, 'ai_choose_album', lambda *a: None)
        got = mr.resolve_with_musicbrainz('/x.mp3', {'artist': 'Wavo Reinqa', 'album': '', 'title': 'Failure'})
        assert got == {'artist': 'Wavo Reinqa', 'album': 'Fahrenheit 1/15, Part 1: The Qdehc Is Ovidx Us', 'title': 'Failure'}

    def test_closest_length_wins(self, monkeypatch):
        import sys
        monkeypatch.setitem(sys.modules, 'musicbrainzngs', self._search([
            {'title': 'Failure', 'artist-credit-phrase': 'Wavo Reinqa', 'length': '296000',
             'release-list': [{'title': 'Wavo Reinqa’s Paev & Gogaub'}]},
            {'title': 'Failure', 'artist-credit-phrase': 'Wavo Reinqa', 'length': '297000',
             'release-list': [{'title': 'Fahrenheit 1/15, Part 1: The Qdehc Is Ovidx Us'}]},
        ]))
        monkeypatch.setattr(mr, 'audio_duration', lambda p: 297.4)
        monkeypatch.setattr(mr, 'lidarr_confirms_album', lambda a, b: False)
        monkeypatch.setattr(mr, 'ai_choose_album', lambda *a: None)
        got = mr.resolve_with_musicbrainz('/x.mp3', {'artist': 'Wavo Reinqa', 'album': '', 'title': 'Failure'})
        assert got['album'] == 'Fahrenheit 1/15, Part 1: The Qdehc Is Ovidx Us'

    def test_no_recording_of_that_length_means_no_answer(self, monkeypatch):
        import sys
        monkeypatch.setitem(sys.modules, 'musicbrainzngs', self._search([
            {'title': 'Freestyle', 'artist-credit-phrase': 'Caz Fokh', 'length': '100000',
             'release-list': [{'title': 'Some Other Freestyle'}]},
        ]))
        monkeypatch.setattr(mr, 'audio_duration', lambda p: 180.0)
        assert mr.resolve_with_musicbrainz('/x.mp3', {'artist': 'Caz Fokh', 'album': '', 'title': 'Freestyle'}) is None

    def test_known_album_is_left_alone(self, monkeypatch):
        monkeypatch.setattr(mr, 'audio_duration', lambda p: pytest.fail('should not look up'))
        assert mr.resolve_with_musicbrainz('/x.mp3', {'artist': 'A', 'album': 'Real Album', 'title': 'T'}) is None


class TestAlbumTagThatRepeatsTheArtist:
    def _tags(self, monkeypatch, **tags):
        import types
        fake = {k: [v] for k, v in tags.items()}
        monkeypatch.setitem(__import__('sys').modules, 'mutagen',
                            types.SimpleNamespace(File=lambda p, easy=False: fake))

    def test_album_equal_to_artist_is_treated_as_empty(self, monkeypatch):
        self._tags(monkeypatch, artist='Wavo Reinqa', album='Wavo Reinqa', title='Failure')
        assert mr.file_tag_meta('/x.mp3') == {'artist': 'Wavo Reinqa', 'album': '', 'title': 'Failure'}

    def test_real_album_is_kept(self, monkeypatch):
        self._tags(monkeypatch, artist='Wavo Reinqa', album='Laqtoe & Naeqz', title='Mural')
        assert mr.file_tag_meta('/x.mp3')['album'] == 'Laqtoe & Naeqz'
