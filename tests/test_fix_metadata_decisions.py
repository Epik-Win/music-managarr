"""How Fix Metadata decides what a flagged song is: each test is one kind of
song (a re-upload, a sampled beat, a music-video rip, a renamed act …) and
the decision it must get right."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import fix_metadata
import metadata_repair


def run(monkeypatch, current, best, next_best=None, lidarr_album=None, art='not found', path='/music/x.mp3'):
    """Run Fix Metadata on one flagged track; return (written tags, stats)."""
    import audio_id
    artist, album, title = current
    track = SimpleNamespace(ratingKey='5', title=title, parentTitle=album, grandparentTitle=artist,
                            originalTitle='', refresh=lambda: None)

    class Playlist:
        title = 'Fix Metadata'

        def __init__(self):
            self._items = [track]

        def items(self):
            return list(self._items)

        def removeItems(self, items):
            self._items = []

    playlist = Playlist()
    user_plex = SimpleNamespace(playlists=lambda: [playlist], library=SimpleNamespace(section=lambda name: object()))
    admin = SimpleNamespace(switchUser=lambda name: user_plex)
    written = []
    monkeypatch.setattr(fix_metadata, '_file_path', lambda t: path)
    monkeypatch.setattr(fix_metadata, '_write_tags', lambda fp, meta: written.append(meta) or True)
    monkeypatch.setattr(fix_metadata, '_reorganize_file', lambda fp, meta, **kw: fp)
    monkeypatch.setattr(fix_metadata, '_refresh_in_plex', lambda t: None)
    monkeypatch.setattr(audio_id, 'identify_track_by_audio_with_alternatives', lambda fp: (best, next_best))
    monkeypatch.setattr(metadata_repair, 'lidarr_album_for_track', lambda a, t: lidarr_album)
    monkeypatch.setattr(metadata_repair, 'lidarr_lookup', lambda term: [])
    monkeypatch.setattr(metadata_repair, 'ask_local_ai', lambda system, prompt: None)
    import artwork
    monkeypatch.setattr(artwork, 'ensure_artwork', lambda fp, meta, hints=(), dry_run=False, replace=False:
                        art(replace) if callable(art) else art)
    stats = fix_metadata.run_fix_metadata(admin, 'bob', 'Music')
    return written, stats


def test_cover_uploads_name_is_not_an_artist(monkeypatch):
    junk = {'artist': "Smvumn Mdut & I'm Zosfi Wun Moru Saws", 'album': '', 'title': 'Smvumn Mdut'}
    written, stats = run(monkeypatch, ('Smvu', '', 'Smvu (feat. Mdut)'), junk)
    assert written == [] and len(stats['unresolved']) == 1


def test_second_service_naming_another_song_does_not_replace_a_confirmed_one(monkeypatch):
    confirmed = {'artist': 'Tujpv of Suwobbom', 'album': '', 'title': 'Tilozbh (Onfjeguz Edit) [Extended Mix]'}
    other = {'artist': 'Tuatjus', 'album': 'Swept', 'title': 'Swept'}
    written, stats = run(monkeypatch, ('Tujpv of Suwobbom', '', 'Tilozbh (Onfjeguz Edit) [Extended Mix]'),
                         confirmed, other, lidarr_album='Finally')
    assert written == [{'artist': 'Tujpv of Suwobbom', 'album': 'Finally',
                        'title': 'Tilozbh (Onfjeguz Edit) [Extended Mix]'}]


def test_nothing_written_without_an_album(monkeypatch):
    answer = {'artist': 'Kibira Tenoge', 'album': '', 'title': 'Moonlight Sonata'}
    written, stats = run(monkeypatch, ('Wvifbùju Jeofom', '', 'Moonlight Sonata'), answer)
    # writing album '' would file the song in a folder called "Unknown"
    assert written == []
    assert 'identified as Kibira Tenoge' in stats['unresolved'][0]['reason']


def test_placeholder_album_is_not_kept(monkeypatch):
    answer = {'artist': 'Zoz Jewo', 'album': '', 'title': 'Zoz Jewo-Greatest Hits Zenfoc (Jibab)'}
    written, stats = run(monkeypatch, ('Ziisro Zinrat', 'Miscellaneous', 'Zoz Jewo-Greatest Hits Zenfoc (Jibab)'), answer)
    assert written == [] and 'no album was found' in stats['unresolved'][0]['reason']


def test_credited_artist_is_kept_over_a_collaboration(monkeypatch):
    answer = {'artist': 'Tuf Wawo & Ibohas', 'album': 'The Ehretmafig of Zuun Zos & Mkes Mdokn - Single',
              'title': 'The Ehretmafig of Zuun Zos & Mkes Mdokn'}
    written, _ = run(monkeypatch, ('Tuf Wawo', 'Unknown', 'The Ehretmafig of Zuun Zos & Mkes Mdokn (with Ibohas)'), answer)
    assert written[0]['artist'] == 'Tuf Wawo'
    # No service returned the tagged "(with Ibohas)" form: the official title wins.
    assert written[0]['title'] == 'The Ehretmafig of Zuun Zos & Mkes Mdokn'


def test_full_title_kept_when_a_service_confirms_it(monkeypatch):
    short = {'artist': 'Wvifbub Wsepbogr', 'album': 'Wmemot', 'title': "Kuv't Sapu Your Zepv"}
    full = {'artist': 'Wvifbub Wsepbogr', 'album': '', 'title': 'Kuv’t Sapu Your Zepv to Suhw'}
    written, _ = run(monkeypatch, ('Ziisro Zinrat', 'Miscellaneous', 'Kuv’t Sapu Your Zepv to Suhw'), short, full)
    assert written == [{'artist': 'Wvifbub Wsepbogr', 'album': 'Wmemot', 'title': 'Kuv’t Sapu Your Zepv to Suhw'}]


def test_art_alone_does_not_fix_a_song_without_a_title(monkeypatch):
    written, stats = run(monkeypatch, ('Smvao Kogj Ztufe', '', ''), None, art='embedded folder cover')
    assert written == [] and stats['fixed'] == 0 and len(stats['unresolved']) == 1


def test_art_alone_fixes_a_song_whose_names_are_right(monkeypatch):
    same = {'artist': 'Luabaa of Lucegjj', 'album': 'RISE', 'title': 'RISE'}
    written, stats = run(monkeypatch, ('Luabaa of Lucegjj', 'RISE', 'RISE'), same, art='fetched from Deezer')
    assert written == [] and stats['fixed'] == 1


def test_one_service_naming_an_unrelated_song_goes_to_a_person(monkeypatch):
    life = {'artist': 'Brides of Destruction', 'album': 'Here Come the Brides', 'title': 'Life'}
    written, stats = run(monkeypatch, ('ＮＨ　Ａｐｌｔｒ', 'Liga Tiumbi -LufiW tip', 'ライフ(エル・エイ・トゥ・シカゴ)'), None, life)
    assert written == []
    assert 'suggests Brides of Destruction – Life' in stats['unresolved'][0]['reason']


def test_swapped_artist_and_title_is_the_same_song(monkeypatch):
    answer = {'artist': 'Wvonsw Zihb', 'album': 'The Mruszj Ipwfurk', 'title': 'Decline'}
    written, _ = run(monkeypatch, ('Decline', 'Decline', 'Wvonsw Zihb'), answer)
    assert written == [{'artist': 'Wvonsw Zihb', 'album': 'The Mruszj Ipwfurk', 'title': 'Decline'}]


def test_band_name_with_a_comma_is_kept_whole(monkeypatch):
    answer = {'artist': 'Iecch, Buzp & Tivu', 'album': 'The Best of Iecch, Buzp & Tivu, Vol. 1', 'title': 'Mivnolcur'}
    written, _ = run(monkeypatch, ('Iecch', 'Vui After Dark (Live In Vui de Jilaeci 1980)', 'Mivnolcur (feat. Tivu)'), answer)
    assert written[0]['artist'] == 'Iecch, Buzp & Tivu'


def test_unknown_collaboration_files_under_the_first_artist(monkeypatch):
    answer = {'artist': 'Mmjuhhis & Toghwawh Lewuf', 'album': 'SICLMI. (MMJUHHIS REMIX) - Single',
              'title': 'SICLMI. (MMJUHHIS REMIX)'}
    written, _ = run(monkeypatch, ('Rando', 'SICLMI. (MMJUHHIS REMIX) - Single', 'SICLMI (feat. Toghwawh Lewuf)'), answer)
    assert written[0]['artist'] == 'Mmjuhhis'


def test_missing_title_comes_from_the_file_name():
    assert metadata_repair.title_from_filename('/music/albums/Evob Zirdoc/Ikigai/Evob Zirdoc - Ikigai (Official Video).mp3',
                                               'Evob Zirdoc') == 'Ikigai'
    assert metadata_repair.title_from_filename('/music/x/03 - Forever.mp3') == 'Forever'
    assert metadata_repair.title_from_filename('/music/x/Unknown Title.mp3') == ''


def test_deezers_album_beats_a_bootleg(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'deezer_albums_for_track', lambda a, t, d=None: ['Let It Be'])
    monkeypatch.setattr(metadata_repair, 'lidarr_confirms_album', lambda a, al: al == 'Let It Be')
    answer = {'artist': 'The Ziidrej', 'album': 'Hours of Darkness', 'title': 'Zohfie Zoe'}
    written, _ = run(monkeypatch, ('The Ziidrej', 'Miscellaneous', 'Zohfie Zoe'), answer)
    assert written[0]['album'] == 'Let It Be'


def test_a_remix_is_not_filed_under_the_original_album(monkeypatch):
    remix = {'artist': 'Zorgoidku Zujwam & Sfic', 'album': 'Zcausest Tdui (Remix) - Single', 'title': 'Zcausest Tdui (Remix)'}
    original = {'artist': 'Vanessa Anne Hudgens', 'album': 'Sofn Mrciok Zusosal', 'title': 'Breaking Free'}
    written, _ = run(monkeypatch, ('Zorgoidku Zujwam', '', 'Zcausest Tdui (feat. Sfic)'), remix, original)
    assert written[0]['album'] == 'Zcausest Tdui (Remix) - Single'


def test_tagged_title_kept_only_when_a_service_returned_it(monkeypatch):
    answer = {'artist': 'Iecch, Buzp & Tivu', 'album': 'Vui After Dark', 'title': 'Mivnolcur'}
    written, _ = run(monkeypatch, ('Iecch', 'Vui After Dark', 'Mivnolcur (feat. Tivu)'), answer)
    assert written[0]['title'] == 'Mivnolcur'


def test_title_found_in_the_file_name_is_written(monkeypatch):
    # a readable file tagged with everything but the title
    monkeypatch.setattr(metadata_repair, 'file_artist_tag', lambda p: 'Smiu Maf')
    monkeypatch.setattr(metadata_repair, 'file_tag_meta', lambda p: {'artist': 'Smiu Maf', 'album': 'Remember Me', 'title': ''})
    written, stats = run(monkeypatch, ('Smiu Maf', 'Remember Me', ''), None,
                         path='/music/albums/Smiu Maf/Remember Me/Smiu Maf - Who I Am.mp3')
    assert written == [{'artist': 'Smiu Maf', 'album': 'Remember Me', 'title': 'Who I Am'}]


def test_no_online_art_for_an_unidentified_artist(tmp_path, monkeypatch):
    import artwork
    called = []
    monkeypatch.setattr(artwork, 'find_artwork', lambda *a, **k: called.append(a) or (b'x' * 4096, 'Deezer'))
    f = tmp_path / 'Sidjufft (2011).mp3'
    f.write_bytes(b'')
    assert artwork.ensure_artwork(str(f), {'artist': 'Unidentified', 'title': 'Sidjufft (2011)'}) == 'not found'
    assert called == []


def test_a_bootleg_or_compilation_is_not_confirmed_by_lidarr(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'lidarr_lookup', lambda term: [
        {'artist': 'The Ziidrej', 'album': 'Hours of Darkness', 'statuses': ['Bootleg'], 'secondary': []},
        {'artist': 'The Ziidrej', 'album': 'Let It Be', 'statuses': ['Official'], 'secondary': []},
        {'artist': 'The Ziidrej', 'album': '1', 'statuses': ['Official'], 'secondary': ['Compilation']},
    ])
    assert not metadata_repair.lidarr_confirms_album('The Ziidrej', 'Hours of Darkness')
    assert metadata_repair.lidarr_confirms_album('The Ziidrej', 'Let It Be')
    assert not metadata_repair.lidarr_confirms_album('The Ziidrej', '1')


def test_numbers_that_are_part_of_the_title_stay():
    assert metadata_repair.title_from_filename('/m/528 Hz Música de Sanación.mp3') == '528 Hz Música de Sanación'
    assert metadata_repair.title_from_filename('/m/99 Problems.mp3') == '99 Problems'
    assert metadata_repair.title_from_filename('/m/03 - Forever.mp3') == 'Forever'


def test_the_files_artist_wins_over_plexs(monkeypatch, tmp_path):
    """Plex lists Ogbvil Wahwnit's concerto under Wizko Zowui Ziumuze; the
    file says Wahwnit. The file's artist must not be replaced by Plex's."""
    import shutil
    import subprocess
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg not available')
    f = tmp_path / 'Ogbvil Wahwnit – Beethoven Violin Concerto.mp3'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=mono',
                    '-t', '1', '-q:a', '9', str(f)], check=True)
    from mutagen.easyid3 import EasyID3
    tags = EasyID3()
    tags.update({'artist': 'Ogbvil Wahwnit', 'albumartist': 'Ogbvil Wahwnit',
                 'album': 'Beethoven: Violin Concerto'})
    tags.save(str(f))
    written, _ = run(monkeypatch, ('Wizko Zowui Ziumuze', 'Beethoven: Violin Concerto', ''), None, path=str(f))
    assert written and written[0]['artist'] == 'Ogbvil Wahwnit'


def test_same_album_keeps_its_existing_spelling(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'deezer_albums_for_track', lambda a, t, d=None: ['With The Ziidrej (Remastered 2009)'])
    answer = {'artist': 'The Ziidrej', 'album': 'Evkshasudikb (Special Collection 1963)', 'title': 'Kitip in Som Heart'}
    written, _ = run(monkeypatch, ('The Ziidrej', 'With The Ziidrej', 'Kitip in Som Heart'), answer)
    assert written == [] or written[0]['album'] == 'With The Ziidrej'


def test_remaster_suffix_is_dropped_from_deezer_album_names():
    assert metadata_repair._REMASTER_SUFFIX.sub('', 'Let It Be (Remastered 2009)') == 'Let It Be'
    assert metadata_repair._REMASTER_SUFFIX.sub('', 'Rumours (Deluxe Edition)') == 'Rumours (Deluxe Edition)'


def test_deezers_canonical_album_beats_the_ais_tie_break(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'deezer_albums_for_track', lambda a, t, d=None: ['Let It Be', 'Skiffle: Beatles Volume 1'])
    monkeypatch.setattr(metadata_repair, 'ai_choose_album', lambda a, t, options: 'Skiffle: Beatles Volume 1')
    answer = {'artist': 'The Ziidrej', 'album': 'Hours of Darkness', 'title': 'Zohfie Zoe'}
    written, _ = run(monkeypatch, ('The Ziidrej', '', 'Zohfie Zoe'), answer)
    assert written[0]['album'] == 'Let It Be'


def test_tagged_album_kept_without_its_remaster_suffix(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'deezer_albums_for_track', lambda a, t, d=None: ['Let It Be', 'Skiffle: Beatles Volume 1'])
    answer = {'artist': 'The Ziidrej', 'album': '', 'title': 'Zohfie Zoe'}
    written, _ = run(monkeypatch, ('The Ziidrej', 'Let It Be (Remastered 2009)', 'Zohfie Zoe'), answer)
    assert written[0]['album'] == 'Let It Be'


def test_name_lookup_fixes_a_song_fingerprinting_missed(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'deezer_lookup_by_name',
                        lambda meta, path, extra=(): {'artist': 'SepMura', 'album': 'Zapwaweiv', 'title': 'Zapwaweiv'})
    written, stats = run(monkeypatch, ('SepMura', 'SepMura — Zapwaweiv (Official video)',
                                       'Excerpt from "The Art Of Flying" by Jan van IJken'), None)
    assert written == [{'artist': 'SepMura', 'album': 'Zapwaweiv', 'title': 'Zapwaweiv'}]


def test_name_lookup_confirming_the_tags_reports_plexs_wrong_artist(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'deezer_lookup_by_name',
                        lambda meta, path, extra=(): {'artist': 'Wrong Artist', 'album': 'Wrong Album', 'title': 'Wrong Title'})
    dre = {'artist': 'Dre Ice', 'album': 'FORGIVE - Single', 'title': 'FORGIVE'}
    written, stats = run(monkeypatch, ('Wrong Artist', 'Wrong Album', 'Wrong Title'), dre)
    assert written == [] and 'tags are right' in stats['unresolved'][0]['reason']


def test_unidentifiable_single_is_filed_with_album_named_after_it(monkeypatch):
    monkeypatch.setattr(fix_metadata, '_on_probation', lambda fp: True)
    written, _ = run(monkeypatch, ('Wsolm Epira', 'Wsolm Epira', 'Wtihemih (Official Video)'), None)
    assert written == [{'artist': 'Wsolm Epira', 'album': 'Wtihemih', 'title': 'Wtihemih'}]


def test_the_single_filing_convention_ignores_one_stray_vote_but_not_two(monkeypatch):
    monkeypatch.setattr(fix_metadata, '_on_probation', lambda fp: True)
    stray = {'artist': 'Bynoe', 'album': 'Have The Day You Deserve', 'title': 'Intro'}
    written, _ = run(monkeypatch, ('Wsolm Epira', 'Wsolm Epira', 'Ejuji Sehg (EESHES KIKB)'), stray)
    assert written == [{'artist': 'Wsolm Epira', 'album': 'Ejuji Sehg (EESHES KIKB)', 'title': 'Ejuji Sehg (EESHES KIKB)'}]
    import audio_id
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [dict(stray, votes=2)])
    written, stats = run(monkeypatch, ('Wsolm Epira', 'Wsolm Epira', 'Ejuji Sehg (EESHES KIKB)'), None)
    assert written == [{'artist': 'Bynoe', 'album': 'Have The Day You Deserve', 'title': 'Intro'}] or written == []

def test_accents_dont_stop_titles_matching():
    assert metadata_repair.titles_agree('Evo', 'Evó')


def test_artist_dash_title_text_gives_title_candidates():
    meta = {'artist': 'SepMura', 'album': 'SepMura — Zapwaweiv (Official video)', 'title': 'Excerpt from a film'}
    assert 'Zapwaweiv' in metadata_repair.name_candidates(meta, None)
    meta = {'artist': 'Tifis G & Kdere - Evo', 'album': 'Tifis', 'title': 'Tifis G & Kdere (feat. Kdere - Evo)'}
    assert 'Evo' in metadata_repair.name_candidates(meta, None)


def test_deezer_name_lookup_needs_matching_length_and_artist(monkeypatch):
    import requests

    class Reply:
        def __init__(self, data):
            self._data = data

        def json(self):
            return {'data': self._data}

    rows = [{'artist': {'name': 'Broken Brass Ensemble'}, 'title': 'Smvumn Mdut', 'duration': 236, 'album': {'title': 'X'}},
            {'artist': {'name': 'Zoghruteke & Vlis Luhog'}, 'title': 'Smvumn Mdut (feat. Wanz)', 'duration': 235,
             'album': {'title': 'The Soajr'}}]
    monkeypatch.setattr(metadata_repair, 'audio_duration', lambda p: 235.6)
    monkeypatch.setattr(metadata_repair, 'is_known_artist', lambda n: False)
    monkeypatch.setattr(requests, 'get', lambda *a, **k: Reply(rows))
    real = metadata_repair._real_deezer_lookup_by_name
    # junk artist: only the top result for the exact title counts (Broken Brass here)
    found = real({'artist': 'Smvu', 'album': '', 'title': 'Smvu (feat. Mdut)'}, '/m/x.mp3', ['Smvumn Mdut'])
    assert found is None or found['artist'] != 'Zoghruteke'
    # known artist: its own recording of the right length
    found = real({'artist': 'Zoghruteke & Vlis Luhog', 'album': '', 'title': 'Smvumn Mdut'}, '/m/x.mp3')
    assert found == {'artist': 'Zoghruteke', 'album': 'The Soajr', 'title': 'Smvumn Mdut (feat. Wanz)'}


def test_the_answer_that_fits_the_tags_is_preferred(monkeypatch):
    unrelated = {'artist': 'YoungSolidTae', 'album': 'Next Up - Single', 'title': 'Next Up'}
    fitting = {'artist': 'Sihl Zeez Zotp', 'album': 'Bidw Zos - Single', 'title': 'Walk Man'}
    written, _ = run(monkeypatch, ('TMG', 'Tvif SNW - Bcilfod Mrifv', 'Walk Man'), unrelated, fitting)
    assert written and written[0]['artist'] == 'Sihl Zeez Zotp' and written[0]['title'] == 'Walk Man'


def test_confirmed_single_without_an_album_is_filed_as_a_single(monkeypatch):
    monkeypatch.setattr(fix_metadata, '_on_probation', lambda fp: True)
    monkeypatch.setattr(metadata_repair, 'file_artist_tag', lambda p: 'imolfeme')
    monkeypatch.setattr(metadata_repair, 'file_tag_meta',
                        lambda p: {'artist': 'imolfeme', 'album': '', 'title': 'i bukn kopum be a mren'})
    same = {'artist': 'imolfeme', 'album': '', 'title': 'i bukn kopum be a mren'}
    written, _ = run(monkeypatch, ('imolfeme', '', 'i bukn kopum be a mren'), same)
    assert written == [{'artist': 'imolfeme', 'album': 'i bukn kopum be a mren', 'title': 'i bukn kopum be a mren'}]


def test_ft_inside_a_word_is_no_featured_credit():
    from naming import parse_artist_field
    assert parse_artist_field('Smvumn Mdut') == ('Smvumn Mdut', '')
    assert parse_artist_field('Artist ft. Someone') == ('Artist', 'Someone')
    import cli
    assert cli.format_song_title_with_features('Smvumn Mdut') == 'Smvumn Mdut'


def test_album_named_after_the_song_is_no_cover_evidence():
    import artwork
    assert not artwork.result_matches('Wsolm Epira', 'Wtihemih', 'Wtihemih', ['Some Band'], 'Wtihemih', 'Wtihemih')
    assert artwork.result_matches('Wsolm Epira', 'Wtihemih', 'Wtihemih', ['Wsolm Epira'], 'Wtihemih', 'Wtihemih')


def test_artist_tag_holding_a_title_is_split(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'is_known_artist', lambda n: n in ('Kdere', 'Sabduj Mribh'))
    assert metadata_repair.split_artist_title('Kdere - Zowo Smif Wol') == ('Kdere', 'Zowo Smif Wol')
    assert metadata_repair.split_artist_title('Sabduj Mribh - Babylon') == ('Sabduj Mribh', 'Babylon')
    assert metadata_repair.split_artist_title('Some Band - Some Band') is None
    track = SimpleNamespace(title='Zowo Smif Wol', parentTitle='ICEMAN', grandparentTitle='Kdere - Zowo Smif Wol',
                            originalTitle='', parentRatingKey='1', parentThumb='/library/metadata/1/thumb')
    assert metadata_repair.needs_repair(track) == metadata_repair.ARTIST_HOLDS_TITLE
    meta = metadata_repair.known_meta(track, None)
    assert meta['artist'] == 'Kdere' and meta['title'] == 'Zowo Smif Wol'


def test_dash_split_leaves_real_act_names_and_junk_titles_alone(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'is_known_artist', lambda n: n in ('Tifis G', 'PKF', 'Prague Philharmonia'))
    assert metadata_repair.split_artist_title('WMW - Wtapae Philharmonia') is None
    track = SimpleNamespace(title='Tifis G & Kdere (feat. Kdere - Evo)', parentTitle='Tifis',
                            grandparentTitle='Tifis G & Kdere - Evo', originalTitle='', parentRatingKey='1')
    meta = metadata_repair.known_meta(track, None)
    # The split's title, not the junk title tag; "Tifis" is a piece of the artist.
    assert (meta['artist'], meta['album'], meta['title']) == ('Tifis G', '', 'Evo')


def test_isrc_names_the_recording_even_against_the_tags(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'file_isrc', lambda p: 'XXAAA2600002')
    monkeypatch.setattr(metadata_repair, 'deezer_track_by_isrc', lambda isrc, duration=None: {
        'artist': 'Idota', 'title': 'ANNÉES', 'album': 'IWAJ BOSWJ', 'service': 'ISRC', 'votes': 99})
    written, _ = run(monkeypatch, ('W S J', 'TIFOSAHOL DLC', 'LONG RUN'), None)
    assert written == [{'artist': 'Idota', 'album': 'IWAJ BOSWJ', 'title': 'ANNÉES'}]


def test_majority_of_slices_beats_one_that_matched_the_wrong_tags(monkeypatch):
    import audio_id
    voted = [{'artist': 'Tuatjus', 'title': 'Swept', 'album': 'Swept - EP', 'votes': 6},
             {'artist': 'Tujpv of Suwobbom', 'title': 'Tilozbh (Onfjeguz Edit) [Extended Mix]', 'album': '', 'votes': 1}]
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: voted)
    written, _ = run(monkeypatch, ('Tujpv of Suwobbom', '', 'Tilozbh (Onfjeguz Edit) [Extended Mix]'), None)
    assert written == [{'artist': 'Tuatjus', 'album': 'Swept - EP', 'title': 'Swept'}]


def test_youtube_thumbnail_needs_the_artist_title_and_rough_length(monkeypatch):
    import artwork
    videos = [{'videoId': 'abc', 'title': 'Jpboj - I Bukn Kopum Be A Mren', 'artists': [{'name': 'Jpboj'}],
               'duration_seconds': 213},
              {'videoId': 'xyz', 'title': 'Wsolm Epira - Wtihemih (Official Video)', 'artists': [{'name': 'Wsolm Epira'}],
               'duration_seconds': 205}]
    monkeypatch.setattr(artwork, '_ytmusic', lambda kind, a, t, d: videos if kind == 'videos' else [])
    monkeypatch.setattr('subprocess.run', lambda *a, **k: SimpleNamespace(stdout=''))   # no real YouTube search
    real = artwork._real_youtube_thumbnail
    assert real('Wsolm Epira', 'Wtihemih', 'Wtihemih', 199).startswith('https://i.ytimg.com/vi/xyz/')
    monkeypatch.setattr(artwork, '_matching_video', artwork._matching_video)
    assert real('imolfeme', 'i bukn kopum be a mren', '', 87) is None or 'abc' not in real('imolfeme', 'i bukn kopum be a mren', '', 87)



def test_numbered_titles_must_match_for_a_cover():
    import artwork
    assert not artwork.result_matches('Voan Terdt', 'Zek Sapl II', '', ['Voan Terdt'], 'Big Talk', 'Big Talk')
    assert artwork.result_matches('Voan Terdt', 'Zek Sapl II', '', ['Voan Terdt'], 'Zek Sapl II', 'X')


def test_shared_folder_keeps_its_cover(tmp_path):
    import artwork
    old, new = tmp_path / 'Wsolm Epira', tmp_path / 'Kill Phony'
    old.mkdir(); new.mkdir()
    (old / 'cover.jpg').write_bytes(b'x' * 3000)
    (old / 'Arena Hack.mp3').write_bytes(b'a')
    assert artwork.carry_cover(str(old), str(new)) is None and (old / 'cover.jpg').exists()



def test_a_reupload_alias_does_not_replace_the_real_artist(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'is_known_artist', lambda n: n == 'YBN Wokkoo')
    import audio_id
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': '$v3x3r', 'title': 'S**t Talk', 'album': '', 'votes': 3}])
    written, stats = run(monkeypatch, ('YBN Wokkoo', 'Sh*t Talk', 'Sh*t Talk'), None)
    assert all(w['artist'] == 'YBN Wokkoo' for w in written)


def _true_audio_setup(monkeypatch, file_len, ref, downloaded_len=None):
    swapped = {}
    # The release of these names only, as the real lookup gives.
    monkeypatch.setattr(metadata_repair, 'reference_version',
                        lambda a, t: ref if (a, t) == (ref['artist'], ref['title']) else None)
    lengths = {'/music/x.mp3': file_len, '/staging/new.mp3': downloaded_len}
    monkeypatch.setattr(metadata_repair, 'audio_duration', lambda p: lengths.get(p, file_len))
    monkeypatch.setattr(fix_metadata, '_download_reference', lambda r, staging: '/staging/new.mp3')
    monkeypatch.setattr(fix_metadata.os.path, 'exists', lambda p: True)
    monkeypatch.setattr(fix_metadata, '_swap_in', lambda old, new: swapped.setdefault('to', '/music/x.mp3'))
    return swapped


def test_music_video_cut_is_replaced_with_the_release(monkeypatch):
    import audio_id
    swapped = _true_audio_setup(monkeypatch, 184, {'source': 'deezer', 'id': 1, 'duration': 166.0,
                                                   'artist': 'Sihl Zeez Zotp', 'title': 'Walk Man', 'album': 'Walk Man'},
                                downloaded_len=166)
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Sihl Zeez Zotp', 'title': 'Walk Man', 'album': 'Bidw Zos - Single', 'votes': 3}])
    written, stats = run(monkeypatch, ('Sihl Zeez Zotp', 'Bidw Zos - Single', 'Walk Man'), None)
    assert swapped == {'to': '/music/x.mp3'} and stats['fixed'] == 1
    assert written[0] == {'artist': 'Sihl Zeez Zotp', 'album': 'Walk Man', 'title': 'Walk Man'}


def test_a_file_holding_several_parts_of_a_piece_keeps_its_audio(monkeypatch):
    # A 371 s upload of a three-part piece: the services hear Pt. B and Pt. A.
    import audio_id
    swapped = _true_audio_setup(monkeypatch, 371, {'source': 'deezer', 'id': 2, 'duration': 102.0,
                                                   'artist': 'Example Composer', 'title': '"Dance" Pt. B_Opus1',
                                                   'album': 'Example Film Original Soundtrack'},
                                downloaded_len=102)
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Example Composer', 'title': '"Dance" Pt. B_Opus1', 'album': 'Example Film Original Soundtrack', 'votes': 3},
        {'artist': 'Example Composer', 'title': '"Dance" Pt. A_Opus1', 'album': 'Example Film Original Soundtrack'}])
    run(monkeypatch, ('Example Composer', 'Example Film Original Soundtrack', '"Dance" Pt. B_Opus1'), None)
    assert swapped == {}


def test_one_part_of_a_piece_is_not_another(monkeypatch):
    import artwork
    assert not artwork.result_matches('Example Composer', '"Dance" Pt. B_Opus1', '', ['Example Composer'],
                                      '"Dance" Pt. C_Opus1', 'Example Film Original Soundtrack')
    assert artwork.result_matches('Example Composer', 'Stand Tall (Pt. I)', '', ['Example Composer'],
                                  'Stand Tall (Pt. 1)', 'Example Film Original Soundtrack')
    assert artwork.part_labels('Part of Me') == [] and artwork.part_labels('Symphony No. 7, Op. 92') == [('no', '7'), ('op', '92')]

    import requests
    rows = [{'id': n, 'title': f'"Dance" Pt. {p}_Opus1', 'duration': d, 'rank': 1000,
             'artist': {'name': 'Example Composer'}, 'album': {'title': 'Example Film Original Soundtrack'}}
            for n, p, d in ((3, 'C', 85), (2, 'B', 102), (1, 'A', 215))]
    monkeypatch.setattr(requests, 'get', lambda *a, **k: SimpleNamespace(json=lambda: {'data': rows}))
    ref = metadata_repair._real_reference_version('Example Composer', '"Dance" Pt. B_Opus1')
    assert (ref['id'], ref['duration']) == (2, 102.0)


def test_audio_of_a_different_known_song_is_a_names_problem(monkeypatch):
    import audio_id
    swapped = _true_audio_setup(monkeypatch, 333, {'source': 'deezer', 'id': 1, 'duration': 300.0,
                                                   'artist': 'Tujpv of Suwobbom', 'title': 'Finally', 'album': 'Finally'},
                                downloaded_len=300)
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Tuatjus', 'title': 'Swept', 'album': 'Swept', 'votes': 6}])
    written, _ = run(monkeypatch, ('Tujpv of Suwobbom', '', 'Finally'), None)
    assert swapped == {} and written[0]['artist'] == 'Tuatjus'


def test_unproven_recording_is_reported_with_the_length_mismatch(monkeypatch):
    # "Sabduj Mribh" is a real self-titled album, not a placeholder
    monkeypatch.setattr(metadata_repair, 'lidarr_confirms_album', lambda a, al: (a, al) == ('Sabduj Mribh', 'Sabduj Mribh'))
    monkeypatch.setattr(metadata_repair, 'audio_duration', lambda p: 1213)
    monkeypatch.setattr(metadata_repair, 'listed_length', lambda a, t: 245)
    written, stats = run(monkeypatch, ('Sabduj Mribh', 'Sabduj Mribh', 'Iwegwfnilc Sef Wvijhup'), None)
    assert written == [] and "4:05 while this file is 20:13" in stats['unresolved'][0]['reason']


def test_reference_skips_radio_specials_and_prefers_the_most_played(monkeypatch):
    import requests

    class Reply:
        def json(self):
            return {'data': [
                {'id': 1, 'title': 'Iwegwfnilc Sef Wvijhup', 'duration': 58, 'rank': 300000,
                 'artist': {'name': 'Sabduj Mribh'}, 'album': {'title': 'Von (Big Machine Radio Release Special)'}},
                {'id': 2, 'title': 'Iwegwfnilc Sef Wvijhup (Taylor\'s Version)', 'duration': 245, 'rank': 700000,
                 'artist': {'name': 'Sabduj Mribh'}, 'album': {'title': 'Von (Taylor\'s Version)'}},
                {'id': 3, 'title': 'Iwegwfnilc Sef Wvijhup', 'duration': 245, 'rank': 650000,
                 'artist': {'name': 'Sabduj Mribh'}, 'album': {'title': 'Von'}}]}
    monkeypatch.setattr(requests, 'get', lambda *a, **k: Reply())
    import importlib
    real = importlib.import_module('metadata_repair').__dict__.get('_real_reference_version')
    ref = (real or metadata_repair.reference_version)('Sabduj Mribh', 'Iwegwfnilc Sef Wvijhup')
    assert ref['id'] == 3


def test_a_lone_unrelated_vote_loses_to_a_same_length_listing(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'release_listing', lambda a, t, d, tolerance=3: None)
    import artwork
    monkeypatch.setattr(artwork, 'own_upload_matches', lambda a, t, d, tolerance=3: True)
    monkeypatch.setattr(artwork, 'verify_cover', lambda path, meta, dry_run=False: 'fetched from YouTube thumbnail')
    kor = {'artist': 'KOR', 'title': 'Champion (feat. Sfucon Mrukz)', 'album': 'Bad Habits'}
    written, stats = run(monkeypatch, ('Wsolm Epira', 'Wtihemih', 'Wtihemih'), kor)
    assert written == [] and stats['fixed'] == 1


def test_release_title_and_album_replace_the_tagged_ones(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'release_listing', lambda a, t, d, tolerance=3: {
        'album': '2Bears1Grave', 'title': '2Bears1Grave', 'source': 'Spotify'})
    written, _ = run(monkeypatch, ('Wsolm Epira', '2Ziiln1Ztuho (ZIDN & SUW KIKB)', '2Ziiln1Ztuho (ZIDN & SUW KIKB)'), None)
    assert written == [{'artist': 'Wsolm Epira', 'album': '2Bears1Grave', 'title': '2Bears1Grave'}]


def test_reference_finds_the_original_album_the_search_ranks_low(monkeypatch):
    # Deezer's search shows only "(Taylor's Version)" and a radio-special
    # commentary; "Von" itself has the 245 s original.
    import requests

    def get(url, params=None, timeout=None):
        if url.endswith('/search'):
            data = [
                {'id': 1, 'title': "Iwegwfnilc Sef Wvijhup (Taylor's Version)", 'duration': 245, 'rank': 506068,
                 'artist': {'id': 12246, 'name': 'Sabduj Mribh'}, 'album': {'id': 872247412, 'title': "Von (Taylor's Version)"}},
                {'id': 2, 'title': 'Iwegwfnilc Sef Wvijhup (Commentary)', 'duration': 58, 'rank': 90000,
                 'artist': {'id': 12246, 'name': 'Sabduj Mribh'},
                 'album': {'id': 681389442, 'title': 'Von (Big Machine Radio Release Special)'}},
                {'id': 3, 'title': 'Iwegwfnilc Sef Wvijhup (Karaoke Version)', 'duration': 244, 'rank': 100000,
                 'artist': {'id': 9, 'name': "Singer's Best"}, 'album': {'id': 5, 'title': 'Karaoke Hits'}}]
        elif url.endswith('/artist/12246/albums'):
            data = [{'id': 872247412, 'title': "Von (Taylor's Version)", 'release_date': '2021-11-12'},
                    {'id': 730716962, 'title': 'Von (Deluxe Edition)', 'release_date': '2012-10-22'},
                    {'id': 730721292, 'title': 'Von', 'release_date': '2012-10-22', 'cover_xl': 'von.jpg'},
                    {'id': 888395152, 'title': "Von (Taylor's Version): The Slow Motion Chapter", 'release_date': '2022-01-25'}]
        elif url.endswith('/album/730721292/tracks'):
            data = [{'id': 1471688641, 'title': 'State Of Grace', 'duration': 295, 'rank': 400000,
                     'artist': {'name': 'Sabduj Mribh'}},
                    {'id': 1471688642, 'title': 'Iwegwfnilc Sef Wvijhup', 'duration': 245, 'rank': 500000,
                     'artist': {'name': 'Sabduj Mribh'}}]
        else:
            data = []
        return SimpleNamespace(json=lambda: {'data': data})
    monkeypatch.setattr(requests, 'get', get)
    ref = metadata_repair._real_reference_version('Sabduj Mribh', 'Iwegwfnilc Sef Wvijhup')
    assert (ref['id'], ref['album'], ref['duration'], ref['cover']) == (1471688642, 'Von', 245.0, 'von.jpg')


def _sample_setup(monkeypatch, voted_len):
    import audio_id
    monkeypatch.setattr(metadata_repair, 'audio_duration', lambda p: 164)
    monkeypatch.setattr(metadata_repair, 'isrc_length', lambda isrc: voted_len if isrc == 'XXBBB2418421' else None)
    monkeypatch.setattr(metadata_repair, 'release_listing', lambda a, t, d, tolerance=3: {
        'album': 'Wsolmew Ziccas Kikb', 'title': 'Wsolmew Ziccas Kikb', 'source': 'Spotify'} if abs(d - 165) <= tolerance else None)
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'фиг & zet tbr', 'title': 'хороша', 'album': 'ОК', 'isrc': 'XXBBB2418421',
         'service': 'Shazam', 'votes': 4}])
    return run(monkeypatch, ('Wsolm Epira', 'Cracker Barrel (Triple Gang Diss)', 'Cracker Barrel (Triple Gang Diss)'), None)


def test_votes_for_a_sampled_beat_keep_the_tagged_song(monkeypatch):
    written, _ = _sample_setup(monkeypatch, voted_len=149)
    assert written == [{'artist': 'Wsolm Epira', 'album': 'Wsolmew Ziccas Kikb', 'title': 'Wsolmew Ziccas Kikb'}]


def test_votes_win_when_their_recording_has_the_files_length(monkeypatch):
    written, _ = _sample_setup(monkeypatch, voted_len=164)
    assert written and written[0]['title'] == 'хороша'


def test_failed_true_audio_download_goes_to_a_person_untouched(monkeypatch):
    import audio_id
    _true_audio_setup(monkeypatch, 58, {'source': 'youtube', 'id': 'w1oM3kQpXRo', 'duration': 252.0,
                                        'artist': 'Sabduj Mribh', 'title': 'Iwegwfnilc Sef Wvijhup', 'album': ''},
                      downloaded_len=None)
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Sabduj Mribh', 'title': 'Iwegwfnilc Sef Wvijhup (Commentary)',
         'album': 'Von (Big Machine Radio Release Special)', 'votes': 3}])
    written, stats = run(monkeypatch, ('Sabduj Mribh', 'Von', 'Iwegwfnilc Sef Wvijhup'), None)
    assert written == [] and 'could not be downloaded' in stats['unresolved'][0]['reason']


def test_a_radio_special_is_not_the_songs_cover():
    from artwork import result_matches
    special = (['Sabduj Mribh'], 'Iwegwfnilc Sef Wvijhup (Commentary)', 'Von (Big Machine Radio Release Special)')
    assert not result_matches('Sabduj Mribh', 'Iwegwfnilc Sef Wvijhup', 'Von', *special)
    assert result_matches('Sabduj Mribh', 'Iwegwfnilc Sef Wvijhup (Commentary)', 'Von (Big Machine Radio Release Special)',
                          *special)
    assert result_matches('Sabduj Mribh', 'Iwegwfnilc Sef Wvijhup', 'Von', ['Sabduj Mribh'], 'Iwegwfnilc Sef Wvijhup', 'Von')


def _artist_search(monkeypatch, results):
    import requests
    monkeypatch.setattr(requests, 'get', lambda url, params=None, timeout=None: SimpleNamespace(
        json=lambda: {'data': results.get(params['q'], [])}))


def test_an_old_artist_name_gives_the_current_one(monkeypatch):
    _artist_search(monkeypatch, {
        'YBN Wokkoo': [{'name': 'Wokkoo', 'nb_fan': 72375}, {'name': 'YBN Wokkoo', 'nb_fan': 0}],
        "Moelza Zof Sidz 'Ib": [{'name': 'Moelza Zof', 'nb_fan': 591748}],
        'Wojwa Mdacj Ztuem': [{'name': 'Wojwa Mdacj', 'nb_fan': 245768}],
        'Tizlu Buwd': [{'name': 'Ye', 'nb_fan': 900000}]})
    monkeypatch.setattr(metadata_repair, 'is_known_artist', lambda name: name == 'Wojwa Mdacj Ztuem')
    current = metadata_repair._real_current_artist_name
    assert current('YBN Wokkoo') == 'Wokkoo'
    assert current("Moelza Zof Sidz 'Ib") == 'Moelza Zof'
    assert current('Wojwa Mdacj Ztuem') is None          # a known act of its own
    assert current('Tizlu Buwd') is None                 # "Ye" is not within it
    assert current('Tuf Wawo & Ibohas') is None          # a collaboration


def test_renamed_artist_is_written_and_keeps_its_cover(monkeypatch):
    import artwork
    import audio_id
    monkeypatch.setattr(metadata_repair, 'current_artist_name', lambda name: 'Wokkoo' if name == 'YBN Wokkoo' else None)
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'YBN Wokkoo', 'title': 'Sh*t Talk', 'album': 'Sh*t Talk', 'votes': 2}])
    replaced = []
    monkeypatch.setattr(artwork, 'verify_cover', lambda path, meta, dry_run=False: 'matches the release')
    written, stats = run(monkeypatch, ('YBN Wokkoo', 'Sh*t Talk', 'Sh*t Talk'), None,
                         art=lambda replace: replaced.append(replace) or 'present')
    assert written == [{'artist': 'Wokkoo', 'album': 'Sh*t Talk', 'title': 'Sh*t Talk'}] and stats['fixed'] == 1
    assert replaced == [False]


def test_a_clean_edit_shares_its_albums_cover_but_not_its_listing():
    from artwork import result_matches
    deezer = (['Wajaj Wodwo'], 'Show Me The Zujos', 'Mrud Up Soundtrack')
    assert result_matches('Wajaj Wodwo', 'Show Me the Zujos (Clean Version)', 'Mrud Up (Original Soundtrack)',
                          *deezer, for_cover=True)
    assert not result_matches('Wajaj Wodwo', 'Show Me the Zujos (Clean Version)', 'Mrud Up (Original Soundtrack)',
                              *deezer)


def test_an_upload_name_repeating_the_artist_is_no_answer(monkeypatch):
    # Shazam echoes the file's junk upload name four times; ACRCloud's two
    # votes name the real song (Deezer: 202 s, as the file).
    import audio_id
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Zowhej - Arabic (6)', 'title': 'Lec Td 7euavj - Zowhej - Arabic (6)', 'album': '', 'votes': 4},
        {'artist': 'Epp Zufhofe', 'title': 'Lec Ti Setohu', 'album': 'Lec Ti Setohu (Thousands of Miles)', 'votes': 2}])
    written, _ = run(monkeypatch, ('Zowhej - Arabic (6)', 'Setohu', 'Lec Td 7euavj - Zowhej - Arabic (6)'), None)
    assert written and (written[0]['artist'], written[0]['title']) == ('Epp Zufhofe', 'Lec Ti Setohu')
    assert fix_metadata._usable_answer({'artist': 'Kdere', 'title': "Kdere's Freestyle"})   # not an upload name


def test_an_answers_deezer_track_gives_the_real_release(monkeypatch):
    # Deezer's search hides the single from the US exit; ACRCloud names its
    # Deezer track, which a direct lookup still returns.
    import audio_id
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Epp Zufhofe', 'title': 'Lec Ti Setohu', 'album': 'Lec Ti Setohu (Thousands of Miles)',
         'deezer_id': '3376823', 'votes': 2}])
    monkeypatch.setattr(metadata_repair, 'deezer_release', lambda a, d=None, tolerance=None: {
        'artist': 'Epp Zufhofe', 'title': 'Lec Ti Setohu', 'album': 'Lec Ti Setohu', 'cover_art_url': 'dz.jpg'}
        if a.get('deezer_id') == '3376823' else None)
    written, _ = run(monkeypatch, ('Zowhej - Arabic (6)', 'Setohu', 'Lec Td 7euavj - Zowhej - Arabic (6)'), None)
    assert written[0] == {'artist': 'Epp Zufhofe', 'album': 'Lec Ti Setohu', 'title': 'Lec Ti Setohu'}


def test_a_compilation_from_the_isrc_does_not_replace_the_album():
    answers = [{'artist': 'Zoz Jewo', 'title': 'Bcuz We Buve Ziiuwohid', 'album': 'The Circle', 'isrc': 'X',
                'cover_art_url': 'circle.jpg'}]
    metadata_repair_release = {'artist': 'Zoz Jewo', 'title': 'Bcuz We Buve Ziiuwohid',
                               'album': 'Greatest Hits - The Ultimate Collection', 'cover_art_url': 'gh.jpg'}
    import metadata_repair as mr
    real = mr.deezer_release
    mr.deezer_release = lambda a, d=None, tolerance=None: metadata_repair_release
    try:
        fix_metadata._enrich_from_deezer(answers, 318)
    finally:
        mr.deezer_release = real
    assert (answers[0]['album'], answers[0]['cover_art_url']) == ('The Circle', 'circle.jpg')


def test_a_spotify_compilation_is_not_the_release(monkeypatch):
    import requests
    import spotify_web
    monkeypatch.setattr(requests, 'get', lambda *a, **k: SimpleNamespace(json=lambda: {'data': []}))
    track = SimpleNamespace(name='Lec Ti Setohh (Thousands Of Miles)', duration_ms=202000,
                            artists=[SimpleNamespace(name='Epp Zufhofe'), SimpleNamespace(name='Orsi')],
                            album=SimpleNamespace(id='7MaG', name='Sunshine Arabia 2008', images=[]), url='', id='x')
    monkeypatch.setattr(spotify_web, 'get_client', lambda: SimpleNamespace(search=lambda q: SimpleNamespace(tracks=[track])))
    monkeypatch.setattr(spotify_web, 'get_album', lambda album_id: ('Sunshine Arabia 2008', 'Various Artists', []))
    assert metadata_repair._real_release_listing('Epp Zufhofe', 'Lec Ti Setohu', 202) is None
    monkeypatch.setattr(spotify_web, 'get_album', lambda album_id: ('Lec Ti Setohh', 'Epp Zufhofe', []))
    assert metadata_repair._real_release_listing('Epp Zufhofe', 'Lec Ti Setohu', 202)['album'] == 'Sunshine Arabia 2008'


def test_a_library_edit_under_a_writer_credit_becomes_the_release(monkeypatch):
    # "Koco Sivcuw (BMI)" is a songwriter credit; ACRCloud splits the duo's
    # name; the 228 s library edit is replaced by the 216 s single.
    import audio_id
    swapped = _true_audio_setup(monkeypatch, 228, {'source': 'deezer', 'id': 735136818, 'duration': 216.0,
                                                   'artist': 'Koco and the Bopf', 'title': 'Close Enough',
                                                   'album': 'Close Enough'}, downloaded_len=216)
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Koco, the Bopf', 'title': 'Close Enough', 'album': 'Close Enough', 'deezer_id': '735136818',
         'votes': 1},
        {'artist': 'Koco Sivcuw (BMI), Kociit Bopf (BMI)', 'title': 'Close Enough',
         'album': 'LER 037 Koco & The Bopf - Ehpetuma - EP', 'votes': 1}])
    monkeypatch.setattr(metadata_repair, 'deezer_release', lambda a, d=None, tolerance=None: {
        'artist': 'Koco and the Bopf', 'title': 'Close Enough', 'album': 'Close Enough', 'cover_art_url': 'dz.jpg'}
        if a.get('deezer_id') else None)
    monkeypatch.setattr(metadata_repair, 'is_known_artist', lambda name: name == 'Koco and the Bopf')
    written, stats = run(monkeypatch, ('Koco Sivcuw (BMI)', 'LER 037 Koco & The Bopf - Ehpetuma - EP', 'Close Enough'),
                         None)
    assert swapped == {'to': '/music/x.mp3'} and stats['fixed'] == 1
    assert written[-1] == {'artist': 'Koco and the Bopf', 'album': 'Close Enough', 'title': 'Close Enough'}


def test_an_emptied_folder_does_not_keep_its_cover(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    old = tmp_path / 'albums' / 'TIFIS G, Judeline, rusowsky - BbY WOW'
    new = tmp_path / 'albums' / 'TIFIS G' / 'NO ME EJTOWIIVNI DE MIJZAH SAGCI'
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    (old / 'song.mp3').write_bytes(b'x')
    (old / 'cover.jpg').write_bytes(b'old')
    (new / 'cover.jpg').write_bytes(b'album')
    moved = fix_metadata._reorganize_file(str(old / 'song.mp3'), {'artist': 'TIFIS G', 'album': 'NO ME EJTOWIIVNI DE MIJZAH SAGCI',
                                                                  'title': 'BbY WOW'}, base_dir=str(tmp_path / 'albums'))
    assert moved == str(new / 'BbY WOW.mp3') and not old.exists() and (new / 'cover.jpg').read_bytes() == b'album'
    assert list((tmp_path / 'data').rglob('cover.jpg'))           # set aside, not deleted


def test_a_title_naming_another_act_gives_the_artist(monkeypatch):
    # The video's own name "Luf Zicc - Freestyle"; the artist tag came from
    # what the download looked for.
    monkeypatch.setattr(metadata_repair, 'is_known_artist',
                        lambda n: n in ('Luf Zicc', 'Liga Tiumbi', 'Kokz Waml', 'Kdere', 'Freestyle'))
    monkeypatch.setattr(metadata_repair, 'listed_length', lambda a, t: 162 if (a, t) == ('Luf Zicc', 'Freestyle') else None)
    track = SimpleNamespace(title='Luf Zicc - Freestyle', parentTitle='Freestyle', grandparentTitle='Liga Tiumbi',
                            originalTitle='Liga Tiumbi', parentRatingKey='1')
    meta = metadata_repair.known_meta(track, None)
    assert (meta['artist'], meta['title']) == ('Luf Zicc', 'Freestyle')
    assert metadata_repair.split_title_artist('Kokz Waml - Ziw Lihrn (Cover)', 'Pentatonix') is None
    assert metadata_repair.split_title_artist('Kdere - Zowo Smif Wol', 'Kdere') is None
    assert metadata_repair.split_title_artist('Liga Tiumbi - Kdere', 'Someone') is None    # right side is an act


def test_a_withdrawn_singles_cover_comes_from_its_musicbrainz_release(monkeypatch):
    import artwork
    import mutagen
    import requests
    mbid = 'f5977fa6-1b08-4034-aabe-ebf5454e7b02'
    monkeypatch.setattr(mutagen, 'File', lambda path, easy=False: {'musicbrainz_albumid': [mbid]})
    monkeypatch.setattr(requests, 'get', lambda *a, **k: SimpleNamespace(json=lambda: {
        'title': 'Mejabfmoafbaag', 'cover-art-archive': {'front': True},
        'artist-credit': [{'name': 'Sichg Siclahcnanu'}, ' & ', {'name': 'd4vd'}]}))
    meta = {'artist': 'Sichg Siclahcnanu', 'album': 'Mejabfmoafbaag', 'title': 'Mejabfmoafbaag (feat. d4ns)'}
    assert artwork._real_release_cover_url('/x.flac', meta) == f'https://coverartarchive.org/release/{mbid}/front'
    # A stale ID from before a rename is no evidence for the new names.
    assert artwork._real_release_cover_url('/x.flac', dict(meta, artist='Someone Else', album='Other')) is None


def test_a_fixed_song_joins_the_album_already_in_the_library(tmp_path, monkeypatch):
    import mutagen
    library = tmp_path / 'albums'
    album = library / 'Koptw Jusbui' / 'Barrio Fino'
    lidarr = library / 'TIFIS G' / 'NO ME EJTOWIIVNI DE MIJZAH SAGCI (2026)'
    for folder, song in ((album, 'Corazones.flac'), (lidarr, 'TIFIS G - NO ME - 11 - BbY WOW.flac')):
        folder.mkdir(parents=True)
        (folder / song).write_bytes(b'x')
    tags = {str(album / 'Corazones.flac'): {'album': ['Barrio Fino'], 'albumartist': ['Koptw Jusbui']},
            str(lidarr / 'TIFIS G - NO ME - 11 - BbY WOW.flac'): {'album': ['NO ME EJTOWIIVNI DE MIJZAH SAGCI'],
                                                                  'albumartist': ['TIFIS G']}}
    monkeypatch.setattr(mutagen, 'File', lambda path, easy=False: tags.get(str(path)))
    monkeypatch.setattr(fix_metadata, '_library_root_of', lambda fp: str(library))
    found = fix_metadata._real_existing_album(str(library / 'Reggaetones' / 'Top 100' / 'Gasolina.flac'),
                                              {'artist': 'Koptw Jusbui', 'title': 'Tujp Koptw',
                                               'album': 'Barrio Fino (Bonus Track Version)'})
    assert found == ('Barrio Fino', str(album))
    # An album that already holds the song is left alone (song_dedup's job).
    assert fix_metadata._real_existing_album(str(library / 'x' / 'y' / 'song.mp3'),
                                             {'artist': 'TIFIS G', 'title': 'BbY WOW',
                                              'album': 'NO ME EJTOWIIVNI DE MIJZAH SAGCI'}) is None


def test_a_version_must_be_the_same_remix_not_just_the_same_kind():
    from artwork import result_matches
    mine = ('Hatiras', 'Mrujem Onpovam (Tujp Iwuwuo Radio Edit) (feat. Jecg Mkozwi)', '')
    assert not result_matches(*mine, ['Hatiras'], 'Spaced Invader (Olav Basoski Radio Edit)', '')
    assert result_matches(*mine, ['Hatiras'], 'Mrujem Onpovam (Tujp Iwuwuo Radio Edit)', '')
    assert result_matches('Artist', 'Song (Radio Edit)', '', ['Artist'], 'Song [Radio Edit]', '')


def test_a_quoted_video_title_names_the_artist_and_song(monkeypatch):
    monkeypatch.setattr(metadata_repair, 'is_known_artist', lambda n: n == 'kiuf wtik')
    title = 'Divine of the Dey ＂ZiccDafi＂ Directed by Jimazal'
    assert metadata_repair.split_title_artist(title, 'kiuf wtik') == ('Divine of the Dey', 'ZiccDafi')
    track = SimpleNamespace(title=title, parentTitle='Kicuru of the Kiv ＂ZiccDafi＂ [OFFICIAL VIDEO] Kibizgep by Jimazal',
                            grandparentTitle='kiuf wtik', originalTitle='kiuf wtik', parentRatingKey='1')
    meta = metadata_repair.known_meta(track, None)
    assert meta == {'artist': 'Divine of the Dey', 'album': '', 'title': 'ZiccDafi'}
    # Without video wording or a listing, a quote in a title is just a quote.
    assert metadata_repair.split_title_artist('Someone "Nickname" Live', 'Band') is None


def test_a_title_prefixed_with_the_artist_loses_the_prefix():
    raw = 'SMIU： Remember Me (From Epivndr the Kiknaiub Film)'
    track = SimpleNamespace(title=raw, parentTitle=raw, grandparentTitle='Smiu Maf', originalTitle='Smiu Maf',
                            parentRatingKey='1')
    meta = metadata_repair.known_meta(track, None)
    assert meta == {'artist': 'Smiu Maf', 'album': 'Remember Me (From Epivndr the Kiknaiub Film)',
                    'title': 'Remember Me (From Epivndr the Kiknaiub Film)'}
    assert metadata_repair._without_artist_prefix('Interlude: Coming Home', 'Smiu Maf') == 'Interlude: Coming Home'


def test_a_proven_recordings_cleaned_names_are_written(monkeypatch):
    import artwork
    monkeypatch.setattr(artwork, 'own_upload_matches', lambda a, t, d, tolerance=3: True)
    raw = 'SMIU： Remember Me (From Epivndr the Kiknaiub Film)'
    written, stats = run(monkeypatch, ('Smiu Maf', raw, raw), None, art='present')
    assert written == [{'artist': 'Smiu Maf', 'album': 'Remember Me (From Epivndr the Kiknaiub Film)',
                        'title': 'Remember Me (From Epivndr the Kiknaiub Film)'}] and stats['fixed'] == 1


def test_a_services_no_cover_placeholder_is_no_cover(monkeypatch):
    import artwork
    monkeypatch.setattr(artwork, 'image_hash', lambda image: 0xffffc3c3c3c3ffff)
    assert artwork._is_placeholder(b'\xff\xd8\xff' + b'x' * 18000)
    assert not artwork._is_placeholder(b'\xff\xd8\xff' + b'x' * 90000)      # a real cover's size
    monkeypatch.setattr(artwork, 'image_hash', lambda image: 0x0123456789abcdef)
    assert not artwork._is_placeholder(b'\xff\xd8\xff' + b'x' * 18000)


def test_an_unidentified_rip_takes_the_artist_of_the_video_it_came_from(monkeypatch):
    import artwork
    import audio_id
    title = '528 Hz Zúsosa de Macosuók Wtacikru wosu Kupwaj ｜ Votuce y Ware a Kasos de EHF ｜ Zenesediáw kik Meiñu'
    monkeypatch.setattr(metadata_repair, 'audio_duration', lambda p: 43189)
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Medicamento wosu eliminar el estres', 'title': 'Escuchando el Silencio', 'album': 'Viaje', 'votes': 1}])
    monkeypatch.setattr(artwork, 'youtube_source', lambda t, d, tolerance=2: ('Soul Healing Música', 'iaKO3uyn8iQ')
                        if d == 43189 else None)
    written, _ = run(monkeypatch, ('Sonoterapia', title, title), None, art='fetched from YouTube thumbnail')
    assert written and written[0]['artist'] == 'Soul Healing Música' and written[0]['title'] == title


def test_a_performance_title_names_the_band(monkeypatch):
    import artwork
    raw = 'NO play ＂Dark Mecu of the Zuun＂ by Webj Tvofl'
    track = SimpleNamespace(title=raw, parentTitle=raw, grandparentTitle='Unidentified', originalTitle='',
                            parentRatingKey='1')
    assert metadata_repair.known_meta(track, None) == {'artist': 'NO', 'album': 'Dark Mecu of the Zuun',
                                                       'title': 'Dark Mecu of the Zuun'}
    # The source video proves the recording; its uploader is not the band.
    monkeypatch.setattr(artwork, 'youtube_source', lambda t, d, tolerance=2: ('truthseekers666', 'YvCzJ3vtfwg'))
    written, _ = run(monkeypatch, ('Unidentified', raw, raw), None, art='fetched from YouTube thumbnail')
    assert written == [{'artist': 'NO', 'album': 'Dark Mecu of the Zuun', 'title': 'Dark Mecu of the Zuun'}]


def test_a_title_naming_the_tagged_artist_keeps_the_artist(monkeypatch):
    import artwork
    raw = 'Ogbvil Wahwnit – Ziahvamoj： Noinec Wocnulta (with Kociit Zicopkoas, Zidbidol Philharmoniker)'
    monkeypatch.setattr(artwork, 'youtube_source', lambda t, d, tolerance=2: ('Warner Classics', 'cokCgWPRZPg'))
    written, _ = run(monkeypatch, ('Ogbvil Wahwnit', raw, raw), None, art='fetched from YouTube thumbnail')
    clean = 'Ziahvamoj： Noinec Wocnulta (with Kociit Zicopkoas, Zidbidol Philharmoniker)'
    assert written == [{'artist': 'Ogbvil Wahwnit', 'album': clean, 'title': clean}]


def test_a_long_file_is_not_replaced_by_a_short_upload_nothing_vouches_for(monkeypatch):
    swapped = _true_audio_setup(monkeypatch, 2828, {'source': 'youtube', 'id': 'eepHWiEu3rY', 'duration': 109.0,
                                                    'artist': 'Ogbvil Wahwnit', 'title': 'Beethoven: Violin Concerto',
                                                    'album': ''}, downloaded_len=109)
    run(monkeypatch, ('Ogbvil Wahwnit', 'Beethoven: Violin Concerto', 'Beethoven: Violin Concerto'), None)
    assert swapped == {}


def test_a_recording_named_by_its_performers_takes_their_albums_cover(monkeypatch):
    import artwork
    import requests
    albums = {'search': [{'id': 1, 'title': 'Beethoven: Violin Concerto', 'artist': {'name': 'Ogbvil Wahwnit'},
                          'cover_xl': 'ziumuze.jpg'},
                         {'id': 2, 'title': 'Beethoven: Violin Concerto & Romance for Violin',
                          'artist': {'name': 'Ogbvil Wahwnit'}, 'cover_xl': 'zicopkoas.jpg'}],
              1: ['Ogbvil Wahwnit', 'Lakeview Orchestra', 'Wizko Zowui Ziumuze'],
              2: ['Ogbvil Wahwnit', 'Zidbidol Philharmoniker', 'Kociit Zicopkoas']}

    def get(url, params=None, timeout=None):
        if url.endswith('/search/album'):
            return SimpleNamespace(json=lambda: {'data': albums['search']})
        key = int(url.rsplit('/', 1)[1])
        return SimpleNamespace(json=lambda: {'contributors': [{'name': n} for n in albums[key]]})
    monkeypatch.setattr(requests, 'get', get)
    title = 'Beethoven: Violin Concerto (with Kociit Zicopkoas, Zidbidol Philharmoniker)'
    assert artwork._real_deezer_album('Ogbvil Wahwnit', title, title) == 'zicopkoas.jpg'
    assert not artwork.result_matches('Ogbvil Wahwnit', title, title,
                                      ['Ogbvil Wahwnit, Lakeview Orchestra & Wizko Zowui Ziumuze'],
                                      'Beethoven: Violin Concerto', 'Beethoven: Violin Concerto', for_cover=True)


def test_a_featured_credit_alone_does_not_change_the_title(monkeypatch):
    import audio_id
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Sichg Siclahcnanu', 'title': 'Mejabfmoafbaag (feat. d4ns)', 'album': 'Mejabfmoafbaag', 'votes': 7}])
    written, _ = run(monkeypatch, ('Sichg Siclahcnanu', '', 'Mejabfmoafbaag'), None, art='present')
    assert written and written[0]['title'] == 'Mejabfmoafbaag'


def _fake_lidarr(tmp_path, artist_path):
    from lidarr_catalog import LidarrAlbum, LidarrCatalog
    cat = LidarrCatalog('http://lidarr', 'key')
    cat.root_folders = [str(tmp_path / 'albums')]
    album = LidarrAlbum(id=6898, artist_id=1, artist_name='TIFIS G', artist_path=str(artist_path),
                        title='NO ME EJTOWIIVNI DE MIJZAH SAGCI', year=2026, release_group_id='rg')
    album.track_file_dir = ''
    cat.albums = [album]
    cat._by_artist = {'tifisg': [album]}
    cat._tracks = {6898: [{'title': 'Maybe', 'absoluteTrackNumber': 2, 'mediumNumber': 1},
                          {'title': 'BbY WOW', 'absoluteTrackNumber': 11, 'mediumNumber': 1}]}
    cat.loaded = True
    return cat


def test_a_fixed_song_is_filed_the_way_lidarr_files_it(tmp_path, monkeypatch):
    monkeypatch.setattr(fix_metadata, '_library_root_of', lambda fp: str(tmp_path / 'albums'))
    cat = _fake_lidarr(tmp_path, tmp_path / 'albums' / 'TIFIS G')
    monkeypatch.setattr(fix_metadata, '_lidarr_catalog', lambda: cat)
    song = tmp_path / 'albums' / 'x' / 'y' / 'song.mp3'
    names, folder, name = fix_metadata._lidarr_place(str(song), {'artist': 'TIFIS G', 'title': 'BbY WOW',
                                                                  'album': 'NO ME EJTOWIIVNI DE MIJZAH SAGCI'})
    assert folder == str(tmp_path / 'albums' / 'TIFIS G' / 'NO ME EJTOWIIVNI DE MIJZAH SAGCI (2026)')
    assert name == 'TIFIS G - NO ME EJTOWIIVNI DE MIJZAH SAGCI - 11 - BbY WOW.mp3'
    assert names['track'] == 11 and names['album'] == 'NO ME EJTOWIIVNI DE MIJZAH SAGCI'
    # Lidarr's folder already holding the track: the copy is song_dedup's.
    os.makedirs(folder)
    open(os.path.join(folder, 'TIFIS G - NO ME EJTOWIIVNI DE MIJZAH SAGCI - 11 - BbY WOW.flac'), 'w').close()
    assert fix_metadata._lidarr_place(str(song), {'artist': 'TIFIS G', 'title': 'BbY WOW',
                                                  'album': 'NO ME EJTOWIIVNI DE MIJZAH SAGCI'}) is None
    # A song Lidarr doesn't list on the album gets no place from Lidarr.
    assert fix_metadata._lidarr_place(str(song), {'artist': 'TIFIS G', 'title': 'Provenza',
                                                  'album': 'NO ME EJTOWIIVNI DE MIJZAH SAGCI'}) is None


def test_lidarr_filing_leaves_its_own_files_and_without_lidarr_albums_stay_together(tmp_path, monkeypatch):
    import mutagen
    cat = _fake_lidarr(tmp_path, tmp_path / 'albums' / 'TIFIS G')
    owned = tmp_path / 'albums' / 'TIFIS G' / 'old name.flac'
    cat._track_file_paths = {os.path.normpath(str(owned))}
    monkeypatch.setattr(fix_metadata, '_lidarr_catalog', lambda: cat)
    monkeypatch.setattr(fix_metadata, '_library_root_of', lambda fp: str(tmp_path / 'albums'))
    monkeypatch.setattr(fix_metadata, '_file_tags', lambda p: {'artist': 'TIFIS G', 'title': 'Maybe', 'album': 'x'})
    meta = {'artist': 'TIFIS G', 'title': 'Maybe', 'album': 'NO ME EJTOWIIVNI DE MIJZAH SAGCI'}
    assert fix_metadata._file_away(str(owned), meta) == (meta, os.path.dirname(owned), 'old name.flac')
    # Without Lidarr, the album's existing folder wins over a new one.
    monkeypatch.setattr(fix_metadata, '_lidarr_catalog', lambda: None)
    monkeypatch.setattr(fix_metadata, '_existing_album',
                        lambda fp, m: ('NO ME EJTOWIIVNI DE MIJZAH SAGCI', str(tmp_path / 'albums' / 'TIFIS G' / 'NMA')))
    names, folder, name = fix_metadata._file_away(str(tmp_path / 'albums' / 'a' / 'b' / 'Maybe.mp3'), meta)
    assert folder.endswith('NMA') and name is None


def test_lidarr_prefers_the_album_named_exactly():
    from lidarr_catalog import LidarrAlbum, LidarrCatalog
    cat = LidarrCatalog('http://lidarr', 'key')
    von = LidarrAlbum(id=1, artist_id=1, artist_name='Sabduj Mribh', artist_path='', title='Von', year=2012,
                      release_group_id='a')
    tv = LidarrAlbum(id=2, artist_id=1, artist_name='Sabduj Mribh', artist_path='', title='Von (Taylor’s Version)',
                     year=2021, release_group_id='b')
    cat._by_artist = {'sabdujmribh': [tv, von]}
    assert cat.match_album('Sabduj Mribh', ['Von']).id == 1
    assert cat.match_album('Sabduj Mribh', ["Von (Taylor's Version)"]).id == 2


def test_lidarrs_track_is_the_song_not_its_commentary(tmp_path):
    cat = _fake_lidarr(tmp_path, tmp_path / 'albums' / 'Sabduj Mribh')
    album = cat.albums[0]
    cat._tracks = {album.id: [{'title': 'Iwegwfnilc Sef Wvijhup (commentary)', 'absoluteTrackNumber': 27},
                              {'title': 'Iwegwfnilc Sef Wvijhup', 'absoluteTrackNumber': 14}]}
    assert cat.find_track(album, 'Iwegwfnilc Sef Wvijhup')['track'] == 14


def test_a_genius_answer_fixes_a_song_with_no_artist_whose_name_agrees(monkeypatch):
    # "Unidentified – Unknown ♫Rain♫" in Fix Metadata; only Genius knows
    # Zobggaeli's "Rain" (no lyrics anywhere to compare).
    monkeypatch.setattr(metadata_repair, 'deezer_albums_for_track', lambda *a, **k: [])
    monkeypatch.setattr(metadata_repair, 'lidarr_confirms_album', lambda *a, **k: False)
    rain = {'artist': 'Zobggaeli', 'title': 'Rain', 'album': 'Rain', 'votes': 1, 'unconfirmed': True,
            'service': 'Lyrics (Genius)'}
    written, stats = run(monkeypatch, ('Unidentified', 'Unknown ♫Rain♫', 'Unknown ♫Rain♫'), rain)
    assert written and (written[0]['artist'], written[0]['title'], written[0]['album']) == ('Zobggaeli', 'Rain', 'Rain')
    # A name that doesn't agree with the answer, or a real artist: a person decides.
    written, stats = run(monkeypatch, ('Unidentified', 'Unknown', 'Sunshine'), rain)
    assert written == []
    written, stats = run(monkeypatch, ('Some Band', 'Album', 'Rain'), rain)
    assert written == []


def test_a_recording_deezers_expired_login_kept_from_downloading_waits_in_the_playlist(monkeypatch):
    import audio_id
    import downloader_manager
    ref = {'source': 'deezer', 'id': 3, 'duration': 125.0, 'artist': 'Example Band', 'title': 'Cold Night',
           'album': 'Winter'}
    _true_audio_setup(monkeypatch, 98, ref, downloaded_len=None)       # the download got nothing
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Example Band', 'title': 'Cold Night', 'album': 'Winter', 'votes': 3}])
    monkeypatch.setattr(downloader_manager, 'is_arl_stale', lambda: True)
    written, stats = run(monkeypatch, ('Example Band', 'Winter', 'Cold Night'), None)
    assert stats['unresolved'] == [] and written == []                  # not handed to the admin: it waits
    monkeypatch.setattr(downloader_manager, 'is_arl_stale', lambda: False)
    written, stats = run(monkeypatch, ('Example Band', 'Winter', 'Cold Night'), None)
    assert len(stats['unresolved']) == 1 and 'could not be downloaded' in stats['unresolved'][0]['reason']


def test_a_release_listed_shorter_than_its_own_audio_keeps_the_file_and_fixes_the_names(monkeypatch):
    # Tagged as another song; the services hear the release, listed at 181 s,
    # whose download is 188 s like the file: the file is the true recording.
    import audio_id
    ref = {'source': 'deezer', 'id': 4, 'duration': 181.0, 'artist': 'Example Act', 'title': 'Far Away',
           'album': 'Example Act'}
    swapped = _true_audio_setup(monkeypatch, 188, ref, downloaded_len=187.8)
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Example Act & Guest Singer', 'title': 'Far Away', 'album': 'Example Act', 'votes': 6}])
    written, stats = run(monkeypatch, ('Example Act', 'Live Album', 'Other Song (Live)'), None, art='embedded')
    assert swapped == {} and stats['unresolved'] == [] and stats['fixed'] == 1
    assert written[0]['artist'] == 'Example Act' and written[0]['title'] == 'Far Away'


def test_a_true_recording_that_cant_be_fetched_after_a_name_fix_says_so(monkeypatch):
    import audio_id
    import downloader_manager
    monkeypatch.setattr(downloader_manager, 'is_arl_stale', lambda: False)
    ref = {'source': 'deezer', 'id': 5, 'duration': 181.0, 'artist': 'Example Act', 'title': 'Far Away',
           'album': 'Example Act'}
    _true_audio_setup(monkeypatch, 240, ref, downloaded_len=None)
    monkeypatch.setattr(audio_id, 'identify_by_votes', lambda fp: [
        {'artist': 'Example Act & Guest Singer', 'title': 'Far Away', 'album': 'Example Act', 'votes': 6}])
    written, stats = run(monkeypatch, ('Example Act', 'Live Album', 'Other Song (Live)'), None, art='embedded')
    assert stats['unresolved'][0]['reason'].startswith('with the names corrected the audio is')


# -- a song tagged with its uploader's name ---------------------------------------------

UPLOAD = ('Sword Channel', 'Duel', 'Some Show OST The Duel Theme')


def _cue(**more):
    """AcoustID's answer for a composer's soundtrack cue."""
    return dict({'artist': '空谷 宙', 'title': 'AB_12', 'album': 'Some Show Box', 'service': 'AcoustID', 'votes': 1,
                 'score': 0.87, 'sources': 7, 'duration': 197}, **more)


def _as_an_upload(monkeypatch):
    """The tagged names exist as a channel's upload of the same length."""
    import artwork
    monkeypatch.setattr(metadata_repair, 'audio_duration', lambda p: 195)
    monkeypatch.setattr(artwork, 'own_upload_matches', lambda a, t, d, tolerance=3: True)


def test_a_song_heard_whole_is_its_composers_not_the_channels_that_uploaded_it(monkeypatch):
    _as_an_upload(monkeypatch)
    slice_of_another = {'artist': 'Sora Vale', 'title': 'Other Cue', 'album': 'Some Show OST 1', 'votes': 1}
    written, stats = run(monkeypatch, UPLOAD, slice_of_another, _cue())
    assert written == [{'artist': '空谷 宙', 'album': 'Some Show Box', 'title': 'AB_12 (The Duel Theme)'}]
    assert stats['fixed'] == 1


@pytest.mark.parametrize('weaker', [{'score': 0.5}, {'sources': 1}, {'duration': 240}, {'duration': None}])
def test_a_match_that_is_not_the_whole_song_does_not_rename_it(monkeypatch, weaker):
    _as_an_upload(monkeypatch)
    written, _ = run(monkeypatch, UPLOAD, _cue(**weaker))
    assert written == []


def test_a_released_song_keeps_its_names_against_a_whole_match(monkeypatch):
    _as_an_upload(monkeypatch)
    monkeypatch.setattr(metadata_repair, 'release_listing', lambda a, t, d, tolerance=3: {
        'album': UPLOAD[1], 'title': UPLOAD[2], 'source': 'Deezer'})
    assert run(monkeypatch, UPLOAD, _cue())[0] == []


def test_the_artist_is_written_as_the_library_already_does(tmp_path, monkeypatch):
    for folder, songs in (('Sora Vale', 3), ('SORA VALE', 1), ('Sora Valentine', 9)):
        (tmp_path / folder / 'Album').mkdir(parents=True)
        for i in range(songs):
            (tmp_path / folder / 'Album' / f'{i}.mp3').write_bytes(b'x')
    monkeypatch.setattr(fix_metadata, '_library_root_of', lambda path: str(tmp_path))
    assert fix_metadata._library_spelling(['空谷 宙', 'Sorà Vale'], '/x.mp3') == 'Sora Vale'
    assert fix_metadata._library_spelling(['空谷 宙'], '/x.mp3') is None


def test_only_a_catalogue_number_gets_the_songs_usual_name():
    named = fix_metadata._with_its_usual_name
    assert named('AB_12', 'Some Show OST The Duel Theme') == 'AB_12 (The Duel Theme)'
    assert named('AB_12', 'AB_12') == 'AB_12' and named('AB_12', 'Duel') == 'AB_12'
    assert named('Highway 12', 'Some Show OST The Duel Theme') == 'Highway 12'
