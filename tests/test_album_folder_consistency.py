"""One requested album must land in exactly one folder."""
import os

from downloader import Downloader


def test_embedded_album_survives_an_artist_or_title_override():
    # deemix embedded "Kdinz the Mia"; the lookup that produced the request
    # context spelled it "Kdinz The Mia". Overriding the title must not drag
    # the album along.
    d = Downloader.__new__(Downloader)
    merged = d._merge_request_context_metadata(
        external_metadata={'artist': 'The Zjatzh Zut', 'title': 'Zihsaip Two Wuufzt (feat. Swan)',
                           'album': 'Kdinz the Mia', 'source': 'deemix'},
        request_context_metadata={'artist': 'The Zjatzh Zut', 'title': 'Zihsaip Two Wuufzt',
                                  'album': 'The Zjatzh Zut - Kdinz The Mia'},
        artist='The Zjatzh Zut', title='Zihsaip Two Wuufzt',
        album='The Zjatzh Zut - Kdinz The Mia',
    )
    assert merged['title'] == 'Zihsaip Two Wuufzt'
    assert merged['album'] == 'Kdinz the Mia'


def test_missing_album_is_still_filled_from_the_request():
    d = Downloader.__new__(Downloader)
    merged = d._merge_request_context_metadata(
        external_metadata={'artist': 'A', 'title': 'B', 'album': ''},
        request_context_metadata={'artist': 'A', 'title': 'B', 'album': 'Some Album'},
        artist='A', title='B', album='Some Album',
    )
    assert merged['album'] == 'Some Album'


def test_existing_folder_is_reused_across_spellings(tmp_path):
    d = Downloader.__new__(Downloader)
    (tmp_path / 'Kdinz the Mia').mkdir()
    assert d._existing_dir_match(str(tmp_path), 'Kdinz The Mia') == 'Kdinz the Mia'
    assert d._existing_dir_match(str(tmp_path), 'Kdinz  the   Mia!') == 'Kdinz the Mia'
    assert d._existing_dir_match(str(tmp_path), 'Love Kiudh Ossigtolinn') == 'Love Kiudh Ossigtolinn'
    assert d._existing_dir_match(str(tmp_path / 'nope'), 'Anything') == 'Anything'


def test_second_track_joins_the_first_tracks_album_folder(tmp_path):
    d = Downloader.__new__(Downloader)
    library = tmp_path / 'albums'

    first = tmp_path / 'one.mp3'
    first.write_bytes(b'x')
    d._organize_downloaded_file(
        str(first), str(library),
        {'artist': 'The Zjatzh Zut', 'title': 'We Swarm', 'album': 'Kdinz the Mia'},
        'The Zjatzh Zut', 'We Swarm', 'Kdinz the Mia', None, {})

    second = tmp_path / 'two.mp3'
    second.write_bytes(b'x')
    out = d._organize_downloaded_file(
        str(second), str(library),
        {'artist': 'The Zjatzh Zut', 'title': 'Zihsaip Two Wuufzt', 'album': 'Kdinz The Mia'},
        'The Zjatzh Zut', 'Zihsaip Two Wuufzt', 'Kdinz The Mia', None, {})

    albums = sorted(p.name for p in (library / 'The Zjatzh Zut').iterdir())
    assert albums == ['Kdinz the Mia']
    assert out.endswith('Kdinz the Mia/Zihsaip Two Wuufzt.mp3')


def test_artist_prefix_is_stripped_from_album_names():
    d = Downloader.__new__(Downloader)
    assert d._clean_album_name('Giupure - MRGOZBIBT', 'Giupure') == 'MRGOZBIBT'
    assert d._clean_album_name('The Zjatzh Zut - Kdinz The Mia', 'The Zjatzh Zut') == 'Kdinz The Mia'
    # Case differences between sources must not defeat it.
    assert d._clean_album_name('giupure - MRGOZBIBT', 'Giupure') == 'MRGOZBIBT'
    # An album genuinely containing " - " is left alone.
    assert d._clean_album_name('Songs - Volume 2', 'Giupure') == 'Songs - Volume 2'
    assert d._clean_album_name('MRGOZBIBT', 'Giupure') == 'MRGOZBIBT'
    assert d._clean_album_name('', 'Giupure') == ''


def test_enriched_metadata_album_is_clean():
    d = Downloader.__new__(Downloader)
    d._read_embedded_tags = lambda *a, **k: None
    d.get_metadata_from_sources = lambda **k: None
    meta = d._enrich_downloaded_metadata(
        '/tmp/x.mp3', 'deemix',
        {'artist': 'Giupure', 'title': 'SIJUK ZLAE', 'album': 'Giupure - MRGOZBIBT'},
        {}, 'Giupure', 'SIJUK ZLAE', 'Giupure - MRGOZBIBT', 0)
    assert meta['album'] == 'MRGOZBIBT'


def test_deemix_prefers_the_release_the_request_belongs_to():
    # DUSTCUTTER is on both the 15-track album and the 3-track EP; with the
    # album known, the album release must win.
    d = Downloader.__new__(Downloader)
    d._has_variant_request_hint = lambda ctx: False
    d._is_official_youtube_request = lambda *a, **k: False
    d._select_best_candidate_with_ai = lambda **k: None

    class FakeDZ:
        class gw:
            @staticmethod
            def search_music(q, type='TRACK', limit=5):
                return {'data': [
                    {'SNG_ID': '1', 'SNG_TITLE': 'DUSTCUTTER', 'ART_NAME': 'Giupure', 'ALB_TITLE': 'MRGOZBIBT II'},
                    {'SNG_ID': '2', 'SNG_TITLE': 'DUSTCUTTER', 'ART_NAME': 'Giupure', 'ALB_TITLE': 'MRGOZBIBT'},
                ]}

    picked = d._deemix_pick_track(FakeDZ(), 'Giupure - DUSTCUTTER', None, 'Giupure', 'DUSTCUTTER',
                                  expected_album='MRGOZBIBT')
    assert picked['ALB_TITLE'] == 'MRGOZBIBT'

    # Without the hint the ranking is unchanged (first best-scoring result).
    picked = d._deemix_pick_track(FakeDZ(), 'Giupure - DUSTCUTTER', None, 'Giupure', 'DUSTCUTTER')
    assert picked['ALB_TITLE'] == 'MRGOZBIBT II'


def _write_mp3(path):
    """A minimal real MP3 so mutagen can attach tags."""
    import base64
    path.write_bytes(base64.b64decode(
        'SUQzAwAAAAAAAP/7kMQAAAAAAAAAAAAAAAAAAAAAAEluZm8AAAAPAAAAAgAAAbAAgICAgICAgICA'
        'gICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgP////////////8='
    ) + b'\x00' * 2048)


def test_album_and_album_artist_follow_the_folder(tmp_path):
    from mutagen.easyid3 import EasyID3
    d = Downloader.__new__(Downloader)
    library = tmp_path / 'albums'

    src = tmp_path / 'in.mp3'
    _write_mp3(src)
    tags = EasyID3()
    # What deemix embedded: every contributor credited, album spelled its way.
    tags['album'] = 'Kdinz the Mia'
    tags['albumartist'] = 'The Zjatzh Zut/Superposition'
    tags.save(str(src))

    out = d._organize_downloaded_file(
        str(src), str(library),
        {'artist': 'The Zjatzh Zut', 'title': 'Starve the Ego', 'album': 'Kdinz the Mia'},
        'The Zjatzh Zut', 'Starve the Ego', 'Kdinz the Mia', None, {})

    written = EasyID3(out)
    assert written['album'] == ['Kdinz the Mia']
    assert written['albumartist'] == ['The Zjatzh Zut']


def test_a_slash_in_the_album_survives_in_the_tag(tmp_path):
    from mutagen.easyid3 import EasyID3
    d = Downloader.__new__(Downloader)
    library = tmp_path / 'albums'
    src = tmp_path / 'in.mp3'
    _write_mp3(src)

    meta = {'artist': 'Zecagwif', 'title': 'Session', 'album': 'Bzrp Music Sessions, Vol. 52/66'}
    out = d._organize_downloaded_file(str(src), str(library), meta,
                                      'Zecagwif', 'Session', meta['album'], None, {})

    # The directory cannot hold a slash; the tag can and should.
    assert 'Bzrp Music Sessions, Vol. 52_66' in out
    assert EasyID3(out)['album'] == ['Bzrp Music Sessions, Vol. 52/66']
    assert meta['album'] == 'Bzrp Music Sessions, Vol. 52/66'


class _FoxDZ:
    """Deezer's search for "Jpboj - The Fox": every version has the same
    SNG_TITLE; only VERSION tells the acapella and instrumental apart."""
    class gw:
        @staticmethod
        def search_music(q, type='TRACK', limit=5):
            base = {'ART_NAME': 'Jpboj', 'ALB_TITLE': 'The Tip (Bcad Kueg the Tip Mak?)',
                    'SNG_TITLE': 'The Tip (Bcad Kueg the Tip Mak?)'}
            return {'data': [dict(base, SNG_ID='971348770', VERSION='(Acapella)'),
                             dict(base, SNG_ID='971348769', VERSION='(Instrumental)'),
                             dict(base, SNG_ID='971348768', VERSION='(Extended Mix)'),
                             dict(base, SNG_ID='970054724', VERSION='')]}


def test_a_plain_request_never_gets_another_version_of_the_song():
    d = Downloader.__new__(Downloader)
    d._select_best_candidate_with_ai = lambda **kw: (_ for _ in ()).throw(AssertionError('no choice to make'))
    picked = d._deemix_pick_track(_FoxDZ(), 'Jpboj - The Fox', 'video_title=Jpboj - The Fox [Official music video HD]',
                                  'Jpboj', 'The Fox')
    assert picked['SNG_ID'] == '970054724'


def test_a_requested_version_is_still_found():
    d = Downloader.__new__(Downloader)
    picked = d._deemix_pick_track(_FoxDZ(), 'Jpboj - The Fox (Instrumental)', None, 'Jpboj', 'The Fox (Instrumental)')
    assert picked['SNG_ID'] == '971348769'


def test_a_vocals_only_file_does_not_pass_as_the_song(tmp_path):
    d = Downloader.__new__(Downloader)
    f = tmp_path / 'Jpboj - The Fox (Acapella).mp3'
    f.write_bytes(b'')
    d._extract_artist_title_from_file = lambda path: ('Jpboj', 'The Tip (Bcad Kueg the Tip Mak?) (Acapella)')
    assert d._is_download_match(str(f), 'Jpboj', 'The Fox') is False
    assert d._is_download_match(str(f), 'Jpboj', 'The Fox (Acapella)') is True
    assert Downloader._variants_of('Strobe (Original Mix)') == set()


class _LiveDZ:
    class gw:
        @staticmethod
        def search_music(q, type='TRACK', limit=5):
            base = {'ART_NAME': 'Ehoha', 'ALB_TITLE': 'x', 'SNG_TITLE': 'Hello'}
            return {'data': [dict(base, SNG_ID='1', VERSION='', DURATION='295'),
                             dict(base, SNG_ID='2', VERSION='(Live at the BBC)', DURATION='301'),
                             dict(base, SNG_ID='3', VERSION='(Live from NYC)', DURATION='318')]}


def test_a_live_video_gets_a_live_version_and_the_ai_sees_the_lengths():
    d = Downloader.__new__(Downloader)
    asked = []

    def choose(**kw):
        asked.append(kw['candidates'])
        return kw['candidates'][1]
    d._select_best_candidate_with_ai = choose
    ctx = 'video_title=Ehoha - Hello | Live from NYC; video_duration=318s'
    picked = d._deemix_pick_track(_LiveDZ(), 'Ehoha - Hello', ctx, 'Ehoha', 'Hello')
    assert [c['raw']['SNG_ID'] for c in asked[0]] == ['2', '3']          # the studio version is out
    assert 'length=5:18' in Downloader._describe_candidates(asked[0])
    assert picked['SNG_ID'] == '3'


def test_a_version_deezer_lacks_leaves_it_to_the_next_tool():
    d = Downloader.__new__(Downloader)
    ctx = 'video_title=Jpboj - The Fox (Live at Wembley)'
    assert d._deemix_pick_track(_FoxDZ(), 'Jpboj - The Fox', ctx, 'Jpboj', 'The Fox') is None


def test_the_final_check_wants_the_version_the_request_names(tmp_path):
    d = Downloader.__new__(Downloader)
    f = tmp_path / 'x.mp3'
    f.write_bytes(b'')
    d._extract_artist_title_from_file = lambda path: ('Ehoha', 'Hello (Live from NYC)')
    assert d._is_download_match(str(f), 'Ehoha', 'Hello', request_context='video_title=Ehoha - Hello (Live from NYC)')
    assert not d._is_download_match(str(f), 'Ehoha', 'Hello', request_context='video_title=Ehoha - Hello')
    d._extract_artist_title_from_file = lambda path: ('Ehoha', 'Hello')
    assert not d._is_download_match(str(f), 'Ehoha', 'Hello', request_context='video_title=Ehoha - Hello (Live)')
    assert not d._is_download_match(str(f), 'Ehoha', 'Hello', request_context='message=the live version please https://x')


def test_a_word_in_a_songs_name_is_not_a_version():
    d = Downloader.__new__(Downloader)
    assert d._requested_variants('Live Your Life', 'video_title=V.O. - Live Your Life (Official Video)') == set()
    assert d._requested_variants('Song', 'video_title=Artist - Song (Official Cover Art)') == set()
