"""The year in music: what a year of plays adds up to, the page, the secret link
and the Plex sign-in that open it, and when a listener is sent theirs."""
import asyncio
import os
import re
import subprocess
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import urljoin

import pytest
import requests

import discord_bot
import wrapped
import wrapped_site
from wrapped import Play


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    for name in ('WRAPPED_PUBLIC_URL', 'WRAPPED_PORT', 'WRAPPED_MIN_PLAYS', 'METADATA_PROXY'):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def play(when, artist='Rebilu Yuzz', title='Paper Lanterns', **more):
    return Play(when=datetime.fromisoformat(when), artist=artist, title=title, **dict({'seconds': 180}, **more))


def year_of_plays():
    plays = []
    for month in range(1, 13):
        for day in range(1, 6):
            plays.append(play(f'2031-{month:02d}-{day:02d}T15:10:00', album='Harbor', genres=('Dream Pop',), released=2024))
        plays.append(play(f'2031-{month:02d}-09T20:00:00', title='Low Tide', album='Harbor', genres=('Dream Pop',), released=2024))
        plays.append(play(f'2031-{month:02d}-10T21:00:00', artist='Mirror Oaks', title=f'Number {month}', album='Counting', released=1994))
    return sorted(plays, key=lambda p: p.when)


# -- the year in numbers ------------------------------------------------------------

def test_the_totals():
    s = wrapped.summarise(year_of_plays(), 2031)
    assert (s['plays'], s['minutes'], s['songs'], s['artists'], s['days']) == (84, 252, 14, 2, 84)


def test_the_favourites_come_by_plays():
    s = wrapped.summarise(year_of_plays(), 2031)
    assert [a['name'] for a in s['top_artists']] == ['Rebilu Yuzz', 'Mirror Oaks']
    assert s['top_songs'][0]['name'] == 'Paper Lanterns' and s['top_songs'][0]['plays'] == 60
    assert [a['name'] for a in s['top_albums']] == ['Harbor', 'Counting']


def test_an_album_counts_once_two_of_its_songs_were_played():
    s = wrapped.summarise([play('2031-01-01T10:00:00', album='Just One')] * 3, 2031)
    assert s['top_albums'] == []


def test_one_song_under_two_spellings_is_one_song_shown_as_usual():
    plays = [play('2031-01-01T10:00:00', title='Paper Lanterns'), play('2031-01-02T10:00:00', title='Paper Lanterns'),
             play('2031-01-03T10:00:00', title='PAPER LANTERNS')]
    s = wrapped.summarise(plays, 2031)
    assert s['songs'] == 1 and s['top_songs'][0]['name'] == 'Paper Lanterns'


def test_a_song_of_unknown_length_counts_as_the_usual_length():
    s = wrapped.summarise([play('2031-01-01T10:00:00', seconds=240), play('2031-01-02T10:00:00', title='Vanished Kite', seconds=0)], 2031)
    assert s['minutes'] == 8


def test_moments():
    plays = [play('2031-03-01T10:00:00'), play('2031-03-02T10:00:00'), play('2031-03-03T10:00:00'),
             play('2031-05-05T10:00:00', title='Low Tide'), play('2031-05-05T11:00:00', title='Low Tide'),
             play('2031-05-05T12:00:00', title='Low Tide'), play('2031-05-05T13:00:00', title='Low Tide')]
    s = wrapped.summarise(plays, 2031)
    assert s['streak'] == {'days': 3, 'from': date(2031, 3, 1), 'to': date(2031, 3, 3)}
    assert s['big_day'] == {'day': date(2031, 5, 5), 'plays': 4, 'minutes': 12}
    assert (s['repeat']['name'], s['repeat']['plays'], s['repeat']['day']) == ('Low Tide', 4, date(2031, 5, 5))
    assert s['first_play']['day'] == date(2031, 3, 1)


def test_songs_asked_for_count_only_when_played():
    s = wrapped.summarise(year_of_plays(), 2031, asked=[('Mirror Oaks', 'Number 3'), ('Nobody', 'Never Played')])
    assert s['asked']['songs'] == 1 and s['asked']['best']['name'] == 'Number 3'
    assert wrapped.summarise(year_of_plays(), 2031, asked=[('Nobody', 'Never Played')])['asked'] is None


@pytest.mark.parametrize('hours, streak, expected', [
    ([23] * 8 + [15] * 2, 1, 'The Night Owl'),
    ([6] * 8 + [15] * 2, 1, 'The Early Bird'),
    ([15] * 10, 60, 'The Marathoner'),
    ([15] * 10, 1, 'The All-Rounder'),
])
def test_the_kind_of_listener(hours, streak, expected):
    plays = [play(f'2031-01-06T{h:02d}:00:00') for h in hours]        # a Monday
    assert wrapped.listener_kind(plays, songs=len(plays), artists=2, top_share=0.1, streak=streak)[1] == expected


# -- what Plex is asked ----------------------------------------------------------------

class FakeSection:
    key = 7

    def __init__(self, tracks):
        self.tracks = tracks

    def searchTracks(self):
        return self.tracks

    def albums(self):
        return [SimpleNamespace(ratingKey=50, year=2024)]

    def all(self):
        return [SimpleNamespace(ratingKey=90, genres=[SimpleNamespace(tag='Dream Pop')])]


def track(key, title, artist='Rebilu Yuzz', **more):
    return SimpleNamespace(**dict(dict(
        ratingKey=key, title=title, grandparentTitle=artist, originalTitle=None, parentTitle='Harbor', duration=200_000,
        parentRatingKey=50, grandparentRatingKey=90, parentThumb='/album', grandparentThumb='/artist', thumb='/song'), **more))


def heard(key, title, when, account=1, artist='Rebilu Yuzz', **more):
    return SimpleNamespace(**dict(dict(
        ratingKey=key, title=title, grandparentTitle=artist, originalTitle=None, parentTitle='Harbor', type='track',
        viewedAt=datetime.fromisoformat(when), accountID=account), **more))


def read(history, tracks, accounts=frozenset({1})):
    server = SimpleNamespace(history=lambda **_kwargs: history)
    section = FakeSection(tracks)
    return wrapped.read_plays(server, section, set(accounts), 2031, wrapped.Library(section))


def test_only_the_listener_s_plays_of_that_year_are_read_oldest_first():
    plays = read([heard(1, 'Low Tide', '2031-06-02T10:00:00'), heard(1, 'Low Tide', '2031-06-01T10:00:00'),
                  heard(1, 'Low Tide', '2031-06-03T10:00:00', account=2), heard(1, 'Low Tide', '2032-01-01T00:00:00')],
                 [track(1, 'Low Tide')])
    assert [p.when.day for p in plays] == [1, 2]
    assert plays[0].seconds == 200 and plays[0].genres == ('Dream Pop',) and plays[0].released == 2024
    assert plays[0].cover == '/album' and plays[0].portrait == '/artist'


def test_a_song_added_again_is_found_by_its_names():
    plays = read([heard(1, 'Low Tide', '2031-06-01T10:00:00')], [track(2, 'Low Tide')])
    assert plays[0].seconds == 200 and plays[0].cover == '/album'


def test_a_deleted_song_keeps_its_names():
    plays = read([heard(1, 'Low Tide', '2031-06-01T10:00:00')], [])
    assert (plays[0].artist, plays[0].title, plays[0].seconds, plays[0].cover) == ('Rebilu Yuzz', 'Low Tide', 0.0, '')


def test_names_are_shown_plainly():
    garbled = 'Café Lune'.encode().decode('latin-1')
    plays = read([heard(1, garbled, '2031-06-01T10:00:00'),
                  heard(2, 'Low Tide (Official Music Video)', '2031-06-01T11:00:00'),
                  heard(3, 'Low Tide (Live)', '2031-06-01T12:00:00')], [])
    assert [p.title for p in plays] == ['Café Lune', 'Low Tide', 'Low Tide (Live)']


def test_an_album_of_various_artists_counts_for_the_song_s_own():
    plays = read([heard(1, 'Low Tide', '2031-06-01T10:00:00', artist='Various Artists')],
                 [track(1, 'Low Tide', artist='Various Artists', originalTitle='Mirror Oaks')])
    assert plays[0].artist == 'Mirror Oaks'


def test_a_play_recorded_twice_counts_once():
    plays = read([heard(1, 'Low Tide', '2031-06-01T10:00:00'), heard(1, 'Low Tide', '2031-06-01T10:00:03'),
                  heard(1, 'Low Tide', '2031-06-01T10:04:00')], [])
    assert len(plays) == 2


# -- the page ---------------------------------------------------------------------------

def test_the_page_tells_the_year():
    page = wrapped.render(wrapped.summarise(year_of_plays(), 2031), 'Robin')
    for needle in ('2031', 'Robin', 'Rebilu Yuzz', 'Paper Lanterns', 'Mirror Oaks', '3 PM is your hour', 'data-count="252"'):
        assert needle in page, needle
    assert wrapped.MARK in page[:2000]


def test_the_page_loads_nothing_from_elsewhere_and_runs_no_script_of_its_own():
    page = wrapped.render(wrapped.summarise(year_of_plays(), 2031), 'Robin')
    assert 'http://' not in page and 'https://' not in page          # (the tab icon's namespace is escaped)
    assert re.findall(r'<script[^>]*>', page) == ['<script src="story.js" defer>'] and 'onclick' not in page


def test_only_songs_with_a_clip_are_played():
    summary = wrapped.summarise(year_of_plays(), 2031)
    assert 'data-clip' not in wrapped.render(summary, 'Robin')
    page = wrapped.render(summary, 'Robin', clips=['first'])
    assert 'data-clip="first"' in page and 'data-clip="artist"' not in page


def test_names_cannot_write_html():
    page = wrapped.render(wrapped.summarise([play('2031-01-01T10:00:00', title='<b>Loud</b>')] * 3, 2031), '"><i>Robin</i>')
    assert '<b>Loud' not in page and '<i>Robin' not in page
    assert '&lt;b&gt;Loud' in page


def test_a_small_year_still_makes_a_page():
    page = wrapped.render(wrapped.summarise([play('2031-12-01T10:00:00')], 2031), 'Robin')
    assert 'Your artist of the year' in page and 'Your top artists' not in page


# -- the songs it plays ---------------------------------------------------------------------

def test_the_songs_played_most_are_heard_and_one_by_the_artist_of_the_year():
    plays = [play(f'2031-01-{d:02d}T10:00:00', title='Paper Lanterns', file='/music/a.mp3') for d in range(1, 9)]
    plays += [play(f'2031-02-{d:02d}T10:00:00', title='Low Tide', file='/music/b.mp3') for d in range(1, 4)]
    plays += [play('2031-03-01T10:00:00', artist='Mirror Oaks', title='Vanished Kite')]
    assert wrapped.songs_to_play(wrapped.summarise(plays, 2031)) == {
        'first': '/music/a.mp3', 'second': '/music/b.mp3', 'artist': '/music/a.mp3'}
    plays += [play('2031-04-01T10:00:00', title='Number 5', file='/music/d.mp3')] * 2
    plays += [play(f'2031-05-{d:02d}T10:00:00', artist='Mirror Oaks', title='Number 6', file='/music/c.mp3') for d in range(1, 7)]
    plays += [play(f'2031-06-{d:02d}T10:00:00', artist='Mirror Oaks', title='Number 7', file='/music/e.mp3') for d in range(1, 6)]
    assert wrapped.songs_to_play(wrapped.summarise(plays, 2031)) == {
        'first': '/music/a.mp3', 'second': '/music/c.mp3', 'third': '/music/e.mp3', 'artist': '/music/b.mp3'}


def test_a_clip_is_cut_from_past_the_opening(tmp_path):
    source, target = str(tmp_path / 'song.wav'), str(tmp_path / 'clip.mp3')
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=60', source], check=True)
    assert wrapped.cut_clip(source, 60, target)
    length = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', target],
                            capture_output=True, text=True, check=True).stdout
    assert abs(float(length) - wrapped.CLIP_SECONDS) < 1


def test_a_song_that_is_gone_makes_no_clip(tmp_path):
    assert not wrapped.cut_clip(str(tmp_path / 'gone.mp3'), 200, str(tmp_path / 'clip.mp3'))
    assert os.listdir(tmp_path) == []


# -- when ----------------------------------------------------------------------------------

@pytest.mark.parametrize('now, year, send', [
    ('2031-11-30T12:00:00', None, False), ('2031-12-01T09:59:00', 2031, False), ('2031-12-01T10:00:00', 2031, True),
    ('2031-12-31T20:59:00', 2031, True), ('2031-12-31T21:00:00', 2031, False), ('2032-01-02T12:00:00', 2031, False),
    ('2032-01-03T12:00:00', None, False)])
def test_drawn_in_december_and_sent_by_day(now, year, send):
    now = datetime.fromisoformat(now)
    assert wrapped.year_due(now) == year and wrapped.may_send(now) == send


# -- pages on disk -------------------------------------------------------------------------

ROBIN, CASEY = 111, 222              # their plex.tv accounts


@pytest.fixture
def plex(monkeypatch):
    state = SimpleNamespace(plays={'robin': year_of_plays(), 'casey': year_of_plays()[:3]}, reads=0)

    def read_plays(server, section, accounts, year, library):
        state.reads += 1
        return state.plays[accounts]
    monkeypatch.setattr(wrapped, 'Library', lambda section: None)
    monkeypatch.setattr(wrapped, 'picture_reader', lambda server: lambda path, size=0: '')
    monkeypatch.setattr(wrapped, 'read_plays', read_plays)
    monkeypatch.setattr(wrapped, '_plex_accounts', lambda server, admin: {'robin': ROBIN, 'casey': CASEY})
    monkeypatch.setattr(wrapped.taste, 'account_ids', lambda server, user, is_admin: user)
    monkeypatch.setattr(wrapped.taste, 'requested_songs', lambda user: [])
    return state


def refresh(now, listeners=('robin', 'casey')):
    return wrapped.refresh(2031, {u: u.title() for u in listeners}, 'robin', lambda: (None, None), now)


NOON = datetime(2031, 12, 10, 12)


def test_a_page_for_whoever_listened_enough(plex):
    records = refresh(NOON)
    assert os.path.exists(wrapped.in_folder(records['robin']['page']))
    assert not {'page', 'key'} & set(records['casey']) and records['casey']['plays'] == 3


def test_a_page_always_goes_with_the_site_it_is_seen_on(plex, data, monkeypatch):
    record = refresh(NOON)['robin']
    web = data / 'web'
    web.mkdir()
    (web / 'story.html').write_text("A new look for {{ name }}: {{ s.top_songs[0].name }} since {{ s['from']|day }}")
    monkeypatch.setattr(wrapped, 'WEB', str(web))
    assert wrapped.page_of(record) == 'A new look for Robin: Paper Lanterns since January 1'


def test_a_page_kept_is_the_page_drawn(plex, monkeypatch):
    plex.plays['robin'] = [play(f'2031-01-{d:02d}T10:00:00', portrait='/face', cover='/cover') for d in range(1, 20)]
    monkeypatch.setattr(wrapped, 'picture_reader', lambda server: lambda path, size=0: f'data:image/jpeg;base64,{path[1:]}{size}' if path else '')
    page = wrapped.page_of(refresh(NOON)['robin'])
    summary = wrapped.summarise(plex.plays['robin'], 2031)
    assert page == wrapped.render(summary, 'Robin', lambda path, size=0: f'data:image/jpeg;base64,{path[1:]}{size}' if path else '')
    assert 'data:image/jpeg;base64,face1200' in page


def test_every_page_has_a_key_of_its_own_that_lasts(plex):
    plex.plays['casey'] = year_of_plays()
    records = refresh(NOON)
    keys = [records[user]['key'] for user in ('robin', 'casey')]
    assert len(set(keys)) == 2 and all(len(key) >= 40 for key in keys)
    assert [r['key'] for r in refresh(NOON + timedelta(days=1)).values()] == keys


def test_a_key_opens_one_record_and_anything_else_none(plex):
    record = refresh(NOON)['robin']
    assert wrapped.of_key(record['key']) == record
    for wrong in ('', 'x', record['key'][:-1], record['key'] + 'x', record['key'].swapcase(), 'clé', record['page']):
        assert wrapped.of_key(wrong) is None, wrong


def test_a_page_is_redrawn_once_a_day(plex):
    page = refresh(NOON)['robin']['page']
    refresh(NOON + timedelta(hours=1))
    assert plex.reads == 2
    assert refresh(NOON + timedelta(hours=24))['robin']['page'] == page
    assert plex.reads == 4


def test_redrawing_keeps_that_they_were_told(plex):
    refresh(NOON)
    wrapped.mark_sent(2031, 'robin', {'message': 5})
    assert refresh(NOON + timedelta(days=1))['robin']['sent']['message'] == 5


def test_a_clip_is_cut_once(plex, monkeypatch):
    plex.plays['robin'] = [play(f'2031-01-{d:02d}T10:00:00', file='/music/a.mp3') for d in range(1, 20)]
    cut = []

    def cut_clip(source, seconds, target):
        cut.append((source, seconds))
        open(target, 'w').close()
        return True
    monkeypatch.setattr(wrapped, 'cut_clip', cut_clip)
    clips = refresh(NOON)['robin']['clips']
    refresh(NOON + timedelta(days=1))
    assert cut == [('/music/a.mp3', 180)] and set(clips) == {'first', 'artist'}


def test_the_owner_and_everyone_the_server_is_shared_with_have_accounts():
    owner = SimpleNamespace(id=ROBIN, users=lambda: [SimpleNamespace(id=CASEY, title='Casey', username='casey99')])
    server = SimpleNamespace(myPlexAccount=lambda: owner)
    assert wrapped._plex_accounts(server, 'Robin') == {'robin': ROBIN, 'casey': CASEY, 'casey99': CASEY}


# -- the site --------------------------------------------------------------------------------

SITE = 'https://music.example.test'


@pytest.fixture
def plex_tv(monkeypatch):
    """plex.tv, where `signs_in` is the account that signs in (None: nobody yet)."""
    state = SimpleNamespace(signs_in=None, asked=[], away=False)

    class Answer:
        def __init__(self, body, status=200):
            self.body, self.status_code = body, status

        def json(self):
            return self.body

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(str(self.status_code))

    def answer(method):
        def call(url, **kwargs):
            state.asked.append((method, url, kwargs))
            if state.away:
                raise requests.ConnectionError('away')
            if method == 'post':
                return Answer({'id': 77, 'code': 'the-code'})
            if url.endswith('/pins/77'):
                return Answer({'authToken': 'the-token' if state.signs_in else None})
            if url.endswith('/user'):
                assert kwargs['headers']['X-Plex-Token'] == 'the-token'
                return Answer({'id': state.signs_in})
            return Answer({})
        return call
    for method in ('get', 'post'):
        monkeypatch.setattr(wrapped_site.requests, method, answer(method))
    return state


@pytest.fixture
def visitor(plex, plex_tv, monkeypatch):
    """Somebody holding Robin's link."""
    monkeypatch.setenv('WRAPPED_PUBLIC_URL', SITE)
    wrapped_site._sign_ins.clear()
    plex.plays['casey'] = [play(f'2031-03-{d:02d}T10:00:00', artist='Mirror Oaks') for d in range(1, 20)]
    refresh(NOON)
    return wrapped_site.create_app().test_client()


def key(user='robin'):
    return wrapped.load()['2031'][user]['key']


def go(visitor, path='', method='get', user='robin'):
    """A page behind a person's link."""
    return getattr(visitor, method)(f'/{key(user)}/{path}', base_url=SITE)


def sign_in(visitor, plex_tv, account, user='robin'):
    go(visitor, 'sign-in', 'post', user)
    plex_tv.signs_in = account
    return go(visitor, 'signed-in', user=user)


@pytest.mark.parametrize('path', [
    '/', '/index.html', '/robots.txt', '/favicon.ico', '/sign-in', '/signed-in', '/site.css', '/story.js', '/clip/first',
    '/wrapped.json', '/site.json', '/' + 'x' * 43, '/' + 'x' * 43 + '/', '/' + 'x' * 43 + '/sign-in', '/' + 'x' * 43 + '/site.css',
    '/../wrapped.py', '/%2e%2e/wrapped.py', '/cl%C3%A9/'])
@pytest.mark.parametrize('method', ['get', 'post', 'head', 'options', 'delete'])
def test_without_a_key_there_is_nothing_at_all(visitor, plex_tv, path, method):
    answer = getattr(visitor, method)(path, base_url=SITE)
    assert answer.status_code == 404 and answer.data == b'' and 'Set-Cookie' not in answer.headers
    assert plex_tv.asked == []


def test_being_signed_in_is_no_way_around_the_key(visitor, plex_tv):
    sign_in(visitor, plex_tv, ROBIN)
    for path in ('/', '/clip/first', '/site.css', f'/{key()[:-1]}/'):
        answer = visitor.get(path, base_url=SITE)
        assert answer.status_code == 404 and answer.data == b'', path


def test_a_link_opens_a_door_with_plex_s_name_on_it(visitor):
    for answer in (go(visitor), visitor.get(f'/{key()}', base_url=SITE, follow_redirects=True)):
        assert answer.status_code == 200 and 'Sign in with Plex' in answer.text and 'Rebilu Yuzz' not in answer.text
        assert wrapped.MARK in answer.text[:2000]


def test_signing_in_happens_on_plex_s_own_page_and_comes_back_to_the_link(visitor):
    address = go(visitor, 'sign-in', 'post').headers['Location']
    assert address.startswith('https://app.plex.tv/auth#?') and 'code=the-code' in address
    assert f'forwardUrl=https%3A%2F%2Fmusic.example.test%2F{key()}%2Fsigned-in' in address


def test_a_listener_sees_their_own_year(visitor, plex_tv):
    assert sign_in(visitor, plex_tv, ROBIN).headers['Location'] == f'/{key()}/'
    assert 'Rebilu Yuzz' in go(visitor).text


def test_someone_else_s_link_stays_closed(visitor, plex_tv):
    answer = sign_in(visitor, plex_tv, ROBIN, user='casey')
    assert answer.status_code == 403 and 'another Plex account' in answer.text
    assert 'Mirror Oaks' not in go(visitor, user='casey').text
    sign_in(visitor, plex_tv, ROBIN)
    assert 'Rebilu Yuzz' in go(visitor).text and 'Mirror Oaks' not in go(visitor, user='casey').text


def test_a_link_alone_shows_nothing_of_the_year(visitor):
    assert go(visitor, 'clip/first').status_code == 404
    assert 'Rebilu Yuzz' not in go(visitor).text


def test_the_access_plex_grants_asks_one_thing_and_is_kept_nowhere(visitor, plex_tv, data):
    sign_in(visitor, plex_tv, ROBIN)
    assert [url.rsplit('/', 1)[-1] for _method, url, kwargs in plex_tv.asked
            if 'X-Plex-Token' in kwargs['headers']] == ['user']
    assert not any(b'the-token' in path.read_bytes() for path in (data / 'wrapped').iterdir())
    assert 'the-token' not in str(visitor.get_cookie('wrapped', domain='music.example.test'))


def test_coming_back_before_signing_in_waits(visitor, plex_tv):
    go(visitor, 'sign-in', 'post')
    answer = go(visitor, 'signed-in')
    assert 'Waiting for Plex' in answer.text and 'http-equiv="refresh"' in answer.text
    assert go(visitor).headers['Location'] == f'/{key()}/signed-in'
    go(visitor, 'sign-out', 'post')
    assert 'Sign in with Plex' in go(visitor).text


def test_nobody_gets_in_without_plex(visitor):
    assert go(visitor, 'signed-in').headers['Location'] == f'/{key()}/'
    visitor.set_cookie('wrapped', 'eyJhY2NvdW50IjoxMTF9.forged.cookie', domain='music.example.test')
    assert 'Sign in with Plex' in go(visitor).text


def test_signing_out(visitor, plex_tv):
    sign_in(visitor, plex_tv, ROBIN)
    go(visitor, 'sign-out', 'post')
    assert 'Rebilu Yuzz' not in go(visitor).text


def test_plex_being_away_is_said_plainly(visitor, plex_tv):
    plex_tv.away = True
    answer = go(visitor, 'sign-in', 'post')
    assert answer.status_code == 502 and "Plex isn&#39;t answering" in answer.text


def test_plex_is_not_flooded_with_sign_ins(visitor, plex_tv):
    for _ in range(wrapped_site.SIGN_INS_PER_MINUTE):
        assert go(visitor, 'sign-in', 'post').status_code == 302
    asked = len(plex_tv.asked)
    assert go(visitor, 'sign-in', 'post').status_code == 429 and len(plex_tv.asked) == asked


def test_a_song_is_heard_only_by_whose_year_it_is(visitor, plex_tv, data):
    (data / 'wrapped' / 'song.mp3').write_bytes(b'0123456789')
    wrapped._update(2031, 'robin', clips={'first': 'song.mp3', 'artist': 'gone.mp3'})
    sign_in(visitor, plex_tv, ROBIN)
    part = visitor.get(f'/{key()}/clip/first', base_url=SITE, headers={'Range': 'bytes=2-4'})
    assert part.status_code == 206 and part.data == b'234'
    for slot in ('artist', 'second', '..%2Fwrapped.json'):
        assert go(visitor, f'clip/{slot}').status_code == 404


def test_the_pages_find_their_files_behind_the_link(visitor):
    assert go(visitor, 'site.css').status_code == 200 and go(visitor, 'story.js').status_code == 200
    for path in ('wrapped.json', 'site.json', 'story.html', 'door.html', '../wrapped.py', '%2e%2e/wrapped.py'):
        answer = go(visitor, path)
        assert answer.status_code == 404 and answer.data == b'', path


@pytest.mark.parametrize('signed_in', [False, True])
def test_everything_a_page_asks_for_is_there(visitor, plex_tv, data, signed_in):
    wrapped._update(2031, 'robin', clips={'first': 'song.mp3'})
    (data / 'wrapped' / 'song.mp3').write_bytes(b'0123456789')
    if signed_in:
        sign_in(visitor, plex_tv, ROBIN)
    page = go(visitor).text
    asked = [a for a in re.findall(r'(?:href|src)="([^"]+)"', page) if not a.startswith('data:')]
    assert 'site.css' in asked and ('story.js' in asked) == signed_in
    for address in asked:
        assert visitor.get(urljoin(f'/{key()}/', address), base_url=SITE).status_code == 200, address
    for address in re.findall(r'action="([^"]+)"', page):
        assert visitor.post(urljoin(f'/{key()}/', address), base_url=SITE).status_code == 302, address


def test_every_answer_is_private_and_locked_down(visitor):
    for path in ('', 'site.css', 'nothing'):
        headers = go(visitor, path).headers
        assert "default-src 'none'" in headers['Content-Security-Policy'] and headers['Cache-Control'] == 'private, no-cache'
        assert headers['X-Robots-Tag'] == 'noindex, nofollow' and headers['Referrer-Policy'] == 'no-referrer'
    go(visitor, 'sign-in', 'post')
    cookie = visitor.get_cookie('wrapped', domain='music.example.test')
    assert cookie.secure and cookie.http_only and cookie.same_site == 'Lax'


def test_the_site_s_secret_is_made_once_and_is_private(data):
    first = wrapped_site._identity()
    assert wrapped_site._identity() == first
    assert os.stat(wrapped.in_folder('site.json')).st_mode & 0o077 == 0


def test_a_link_is_tried_before_anyone_is_sent_it(plex, monkeypatch):
    refresh(NOON)
    server = wrapped_site.serve('127.0.0.1', 0)
    try:
        monkeypatch.setenv('WRAPPED_PUBLIC_URL', f'http://127.0.0.1:{server.server_port}')
        assert wrapped_site.reachable(wrapped.link({'key': key()}))
        assert not wrapped_site.reachable(wrapped.link({'key': 'x' * 43}))
    finally:
        server.shutdown()
        server.server_close()
    assert not wrapped_site.reachable(wrapped.link({'key': key()}))


# -- sending the links ---------------------------------------------------------------------------

@pytest.fixture
def edits():
    return []


@pytest.fixture
def discord_side(plex, edits, monkeypatch):
    sent = []

    class Message:
        id = 101

        async def edit(self, **kwargs):
            edits.append(kwargs)

    class Thread:
        id = 55

        async def send(self, content=None, **kwargs):
            sent.append((content, kwargs))
            return Message()

        async def fetch_message(self, _message_id):
            return Message()

    async def channel():
        return SimpleNamespace(guild=None)

    async def thread(_channel, _member):
        return Thread()
    members = {'robin.disc': SimpleNamespace(mention='<@1>', display_name='Robin'),
               'casey.disc': SimpleNamespace(mention='<@2>', display_name='Casey')}
    monkeypatch.setenv('PLEX_URL', 'http://plex.example.test')
    monkeypatch.setenv('WRAPPED_PUBLIC_URL', SITE)
    monkeypatch.setattr(wrapped_site, 'reachable', lambda link: True)
    monkeypatch.setattr(discord_bot.bot, 'get_channel', lambda channel_id: Thread())
    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING', {'robin.disc': 'robin', 'casey.disc': 'casey'})
    monkeypatch.setattr(discord_bot, '_requests_channel', channel)
    monkeypatch.setattr(discord_bot, '_request_thread', thread)
    monkeypatch.setattr(discord_bot, '_member_by_account', lambda guild, handle: members.get(handle))
    monkeypatch.setattr(discord_bot, 'requester_server', lambda url, user: None)
    monkeypatch.setattr(discord_bot, 'find_music_section', lambda server: None)
    return sent


def tick(now=NOON):
    asyncio.run(discord_bot._send_wrap_ups(now))


def test_everyone_with_a_year_is_sent_it_once(discord_side):
    tick()
    tick(NOON + timedelta(minutes=30))
    tick(NOON + timedelta(days=2))
    assert [content for content, _ in discord_side] == ['<@1>']
    kwargs = discord_side[0][1]
    assert '2031' in kwargs['embed'].title and kwargs['view'].children[0].url == f'{SITE}/{key()}/'


def test_everyone_is_sent_their_own_link(discord_side, plex):
    plex.plays['casey'] = year_of_plays()
    tick()
    assert [(content, kwargs['view'].children[0].url) for content, kwargs in discord_side] == [
        ('<@1>', f"{SITE}/{key('robin')}/"), ('<@2>', f"{SITE}/{key('casey')}/")]


def test_a_new_key_replaces_the_link_in_the_message_already_sent(discord_side, edits):
    tick()
    wrapped._update(2031, 'robin', key='n' * 43)
    tick(NOON + timedelta(minutes=15))
    tick(NOON + timedelta(minutes=30))
    assert len(discord_side) == 1 and [e['view'].children[0].url for e in edits] == [f"{SITE}/{'n' * 43}/"]


def test_nobody_is_sent_a_link_that_does_not_open(discord_side, monkeypatch):
    monkeypatch.setattr(wrapped_site, 'reachable', lambda link: False)
    tick()
    assert discord_side == []
    monkeypatch.setattr(wrapped_site, 'reachable', lambda link: True)
    tick(NOON + timedelta(minutes=30))
    assert len(discord_side) == 1


@pytest.mark.parametrize('now', [datetime(2031, 11, 20, 12), datetime(2031, 12, 10, 3), datetime(2032, 1, 1, 12)])
def test_nobody_is_told_out_of_season_or_at_night(discord_side, now):
    tick(now)
    assert discord_side == []


def test_without_a_site_there_is_no_wrap_up(discord_side, monkeypatch):
    monkeypatch.delenv('WRAPPED_PUBLIC_URL')
    tick()
    assert discord_side == [] and not os.path.exists(wrapped.folder())


def test_one_listener_s_trouble_is_not_another_s_and_is_tried_again(discord_side, plex, monkeypatch):
    plex.plays['casey'] = year_of_plays()
    real = discord_bot._request_thread

    async def broken_for_robin(channel, member):
        if member.display_name == 'Robin':
            raise RuntimeError('Discord is away')
        return await real(channel, member)
    monkeypatch.setattr(discord_bot, '_request_thread', broken_for_robin)
    tick()
    assert [content for content, _ in discord_side] == ['<@2>']
    monkeypatch.setattr(discord_bot, '_request_thread', real)
    tick(NOON + timedelta(minutes=30))
    assert [content for content, _ in discord_side] == ['<@2>', '<@1>']
