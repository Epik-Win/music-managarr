"""Identifying a song by its sung lyrics when fingerprinting finds nothing."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import lyrics_id

FREESTYLE = ("Keep it close for the long end of the road with the gulls all of my hours for tides "
             "we won't fall out over nothing I left my lantern on low I left my window on wide")
HEARD = ("Keep it close for the lone end of the road with the gulls all of my hours for tides "
         "we won't fall out by nothing I left my lanterns on low I left my window on wide")
OTHER = ("You're drifting off can't pretend that nothing's moved resting in the harbor of the days "
         "we kept back when we were steady before the tide went out")


def test_an_instrumental_has_no_vocals():
    assert not lyrics_id.has_vocals("Thank you for watching. ♪ Music ♪")
    assert lyrics_id.has_vocals(HEARD)


def test_the_right_lyrics_score_far_above_the_wrong_ones():
    right, wrong = lyrics_id.lyrics_score(HEARD, FREESTYLE), lyrics_id.lyrics_score(HEARD, OTHER)
    assert right >= lyrics_id.MATCH_SCORE > wrong + lyrics_id.MATCH_LEAD


def test_whispers_unpunctuated_lines_are_split_at_capitals():
    lines = lyrics_id.search_lines("You're drifting off Can't pretend that nothing's moved Resting in the "
                                   "harbor of the days we kept. WHERE WE REPROMIG ALONE BY If I", 3)
    assert "Resting in the harbor of the days" in lines and not any(l.isupper() for l in lines)


def test_result_titles_are_read_both_ways_round():
    assert ('Jux Waru', 'Yyoj We Diyo Naeeniser') in lyrics_id._pairs_from_title(
        'Yyoj We Diyo Naeeniser Lyrics - Jux Waru')
    assert lyrics_id._pairs_from_title('Wolves lyrics by Hizd Gawi Nutkog, 8 meanings') == [('Hizd Gawi Nutkog', 'Wolves')]


def _identify(monkeypatch, records, length):
    monkeypatch.setattr(lyrics_id, 'ENABLED', True)
    monkeypatch.setattr(lyrics_id, 'genius_search', lambda t: [])
    monkeypatch.setattr(lyrics_id, 'candidates', lambda t, genius=None: [('Caz Fokh', 'Freestyle'), ('Jux Waru', 'Beautiful')])
    monkeypatch.setattr(lyrics_id, '_lrclib', lambda a, t: records.get((a, t), []))
    monkeypatch.setattr(lyrics_id, '_duration', lambda p: length)
    return lyrics_id._real_identify('/music/x.mp3', transcript=HEARD)


def test_a_lyrics_match_at_the_files_length_identifies_it(monkeypatch):
    records = {('Caz Fokh', 'Freestyle'): [{'artistName': 'Caz Fokh', 'trackName': 'Freestyle', 'albumName': 'Xia Yujk',
                                            'duration': 162.0, 'plainLyrics': FREESTYLE}],
               ('Jux Waru', 'Beautiful'): [{'artistName': 'Jux Waru', 'trackName': 'Beautiful', 'duration': 318.0,
                                            'plainLyrics': OTHER}]}
    found = _identify(monkeypatch, records, 163)
    assert (found['artist'], found['title'], found['votes'], found['service']) == ('Caz Fokh', 'Freestyle', 2, 'Lyrics')
    # Another length: the song, maybe not this recording — only a suggestion.
    assert _identify(monkeypatch, records, 240)['votes'] == 1


def test_no_clear_lyrics_match_identifies_nothing(monkeypatch):
    records = {('Jux Waru', 'Beautiful'): [{'artistName': 'Jux Waru', 'trackName': 'Beautiful', 'duration': 163.0,
                                            'plainLyrics': OTHER}]}
    assert _identify(monkeypatch, records, 163) is None


def test_web_searches_keep_within_their_allowance(tmp_path, monkeypatch):
    monkeypatch.setattr(lyrics_id, '_BUDGET_FILE', str(tmp_path / 'budget.json'))
    monkeypatch.setattr(lyrics_id, 'SEARX_PER_DAY', 2)
    monkeypatch.setattr(lyrics_id, 'SEARX_INTERVAL', 0)
    assert lyrics_id._spend_search() and lyrics_id._spend_search() and not lyrics_id._spend_search()
    monkeypatch.setattr(lyrics_id, 'SEARX_PER_DAY', 99)
    lyrics_id._pause_searches()
    assert not lyrics_id._spend_search()                               # paused after a suspension


def test_lyrics_are_tried_only_when_fingerprinting_finds_nothing(monkeypatch):
    import audio_id
    import mutagen
    monkeypatch.setattr(mutagen, 'File', lambda path: SimpleNamespace(info=SimpleNamespace(length=200)))
    monkeypatch.setattr(audio_id.subprocess, 'run', lambda *a, **k: None)          # no slices made
    monkeypatch.setattr(audio_id, '_identify_with_acoustid', lambda path: None)
    monkeypatch.setattr(lyrics_id, 'identify', lambda path, transcript=None: {
        'artist': 'Caz Fokh', 'title': 'Freestyle', 'album': 'Xia Yujk', 'service': 'Lyrics', 'votes': 2})
    assert audio_id.identify_by_votes('/music/x.mp3')[0]['service'] == 'Lyrics'
    monkeypatch.setattr(audio_id, '_identify_with_acoustid', lambda path: {'artist': 'A', 'title': 'B'})
    assert audio_id.identify_by_votes('/music/x.mp3')[0]['service'] == 'AcoustID'


RAIN = ("And we jeef it nud oqn todml, dif I had to walk it back Now I, I, I, never tried to keep that rain "
        "off of your coat Got me standing in the rain Rain, rain, come around, never till we learn again "
        "Rain, rain, come around, come around, come around Now I, I, I Quwig dgeiz to keep that raincoat from you")


def test_without_lyrics_to_compare_genius_top_answer_is_only_a_suggestion(monkeypatch):
    # Gipfwioxu's "Rain" is on Genius only; LRCLIB has no lyrics for it.
    genius = [("If there's no map and key, key", [('Yuqk', 'Oqn of the Hleyb'), ('AKMI', 'Fafa Yfom Htaojkl')]),
              ("And we jeef it nud oqn todml, dif", [('Gipfwioxu', 'Rain'), ('Kokqv', 'Vmilav Paelg')]),
              ("Now I, I, I Quwig dgeiz to", [('Fawi Famuzu', 'It’s Not Xia Mihi')])]
    assert lyrics_id.unconfirmed_suggestion(RAIN, genius) == ('Gipfwioxu', 'Rain')
    monkeypatch.setattr(lyrics_id, '_duration', lambda p: 213.0)
    monkeypatch.setattr(lyrics_id, 'genius_search', lambda t: genius)
    monkeypatch.setattr(lyrics_id, '_lrclib', lambda a, t: [])
    monkeypatch.setattr(lyrics_id, 'ENABLED', True)
    found = lyrics_id._real_identify('/m/rain.mp3', transcript=RAIN)
    assert (found['artist'], found['title'], found['votes'], found['unconfirmed']) == ('Gipfwioxu', 'Rain', 1, True)


def test_a_title_not_sung_or_two_candidates_suggest_nothing():
    assert lyrics_id.unconfirmed_suggestion(RAIN, [("x", [('Yuqk', 'Oqn of the Hleyb')])]) is None
    two = [("a", [('Gipfwioxu', 'Rain')]), ("b", [('Maq Kqulm', 'rain rain come around')])]
    assert lyrics_id.unconfirmed_suggestion(RAIN, two) is None


def test_repeated_lines_are_searched_once():
    lines = lyrics_id.search_lines("Now I, I, I, quwig dgeiz to keep that rain off. "
                                   "Now I, I, I Quwig dgeiz to keep that raincoat off.", 8)
    assert len(lines) == 1


def test_an_unconfirmed_suggestion_is_never_applied_on_its_own():
    import fix_metadata
    known = {'artist': 'Unidentified', 'title': 'Rain', 'album': 'Rain'}
    answer = {'artist': 'Gipfwioxu', 'title': 'Rain', 'votes': 1, 'unconfirmed': True}
    assert not fix_metadata._supported(known, answer, [answer], names=['Rain'])


def test_acoustid_lookups_send_the_users_key_when_set(monkeypatch):
    import sys
    import audio_id
    from types import SimpleNamespace
    sent = []

    class WebServiceError(Exception):
        pass

    fake = SimpleNamespace(fingerprint_file=lambda path: (212.4, b'AQADtE'), WebServiceError=WebServiceError)
    few = {'id': 'rec-2', 'title': 'Upload', 'artists': [{'name': 'Some Channel'}], 'sources': 1}
    many = {'id': 'rec-1', 'title': 'A Song', 'artists': [{'name': 'An Artist'}], 'sources': 7}
    reply = {'status': 'ok', 'results': [{'score': 0.97, 'recordings': [few, many]}]}
    monkeypatch.setitem(sys.modules, 'acoustid', fake)
    monkeypatch.setattr(audio_id.requests, 'post', lambda url, data=None, timeout=None: sent.append((url, data))
                        or SimpleNamespace(status_code=200, json=lambda: reply))
    monkeypatch.setattr(audio_id, 'ACOUSTID_API_KEY', 'app-key')
    monkeypatch.setattr(audio_id, 'ACOUSTID_USER_KEY', 'user-key')
    # The name most people submitted comes first.
    assert audio_id.acoustid_match('/music/a.flac') == [(0.97, 'rec-1', 'A Song', 'An Artist', 7),
                                                         (0.97, 'rec-2', 'Upload', 'Some Channel', 1)]
    url, params = sent[0]
    assert url.startswith('https://api.acoustid.org/') and params['user'] == 'user-key'
    assert params['client'] == 'app-key' and params['duration'] == 212 and params['fingerprint'] == 'AQADtE'
    monkeypatch.setattr(audio_id, 'ACOUSTID_USER_KEY', '')
    audio_id.acoustid_match('/music/a.flac')
    assert 'user' not in sent[1][1]
    reply.clear()
    reply.update(status='error', error={'message': 'invalid user API key'})
    try:
        audio_id.acoustid_match('/music/a.flac')
        raise AssertionError('an error is not "no match"')
    except WebServiceError as exc:
        assert 'invalid user API key' in str(exc)
