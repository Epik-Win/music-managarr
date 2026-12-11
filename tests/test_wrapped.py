"""The year in music: what a year of plays adds up to, the page, where pages
are served, and when a listener is sent theirs."""
import asyncio
import os
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import discord
import pytest

import discord_bot
import wrapped
from wrapped import Play


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    for name in ('WRAPPED_PUBLIC_URL', 'WRAPPED_ENABLED', 'WRAPPED_PORT', 'WRAPPED_MIN_PLAYS', 'METADATA_PROXY'):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def play(when, artist='Zulemo Vark', title='Paper Lanterns', **more):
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
    assert [a['name'] for a in s['top_artists']] == ['Zulemo Vark', 'Mirror Oaks']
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


def track(key, title, artist='Zulemo Vark', **more):
    return SimpleNamespace(**dict(dict(
        ratingKey=key, title=title, grandparentTitle=artist, originalTitle=None, parentTitle='Harbor', duration=200_000,
        parentRatingKey=50, grandparentRatingKey=90, parentThumb='/album', grandparentThumb='/artist', thumb='/song'), **more))


def heard(key, title, when, account=1, artist='Zulemo Vark', **more):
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
    assert (plays[0].artist, plays[0].title, plays[0].seconds, plays[0].cover) == ('Zulemo Vark', 'Low Tide', 0.0, '')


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

def test_the_page_tells_the_year_and_loads_nothing():
    page = wrapped.render(wrapped.summarise(year_of_plays(), 2031), 'Robin')
    for needle in ('2031', 'Robin', 'Zulemo Vark', 'Paper Lanterns', 'Mirror Oaks', '3 PM is your hour'):
        assert needle in page, needle
    assert '<script' not in page and 'http://' not in page and 'https://' not in page
    assert wrapped.MARK in page[:2000]


def test_names_cannot_write_html():
    page = wrapped.render(wrapped.summarise([play('2031-01-01T10:00:00', title='<b>Loud</b>')] * 3, 2031), '<i>Robin</i>')
    assert '<b>Loud' not in page and '<i>Robin' not in page
    assert '&lt;b&gt;Loud' in page


def test_a_small_year_still_makes_a_page():
    page = wrapped.render(wrapped.summarise([play('2031-12-01T10:00:00')], 2031), 'Robin')
    assert 'Your artist of the year' in page and 'Your top artists' not in page


# -- when ----------------------------------------------------------------------------------

@pytest.mark.parametrize('now, year, send', [
    ('2031-11-30T12:00:00', None, False), ('2031-12-01T09:59:00', 2031, False), ('2031-12-01T10:00:00', 2031, True),
    ('2031-12-31T20:59:00', 2031, True), ('2031-12-31T21:00:00', 2031, False), ('2032-01-02T12:00:00', 2031, False),
    ('2032-01-03T12:00:00', None, False)])
def test_drawn_in_december_and_sent_by_day(now, year, send):
    now = datetime.fromisoformat(now)
    assert wrapped.year_due(now) == year and wrapped.may_send(now) == send


# -- pages on disk -------------------------------------------------------------------------

@pytest.fixture
def plex(monkeypatch):
    state = SimpleNamespace(plays={'robin': year_of_plays(), 'casey': year_of_plays()[:3]}, reads=0)

    def read_plays(server, section, accounts, year, library):
        state.reads += 1
        return state.plays[accounts]
    monkeypatch.setattr(wrapped, 'Library', lambda section: None)
    monkeypatch.setattr(wrapped, 'picture_reader', lambda server: lambda path, size=0: '')
    monkeypatch.setattr(wrapped, 'read_plays', read_plays)
    monkeypatch.setattr(wrapped.taste, 'account_ids', lambda server, user, is_admin: user)
    monkeypatch.setattr(wrapped.taste, 'requested_songs', lambda user: [])
    return state


def refresh(now, listeners=('robin', 'casey')):
    return wrapped.refresh(2031, {u: u.title() for u in listeners}, 'robin', lambda: (None, None), now)


NOON = datetime(2031, 12, 10, 12)


def test_a_page_for_whoever_listened_enough(plex):
    records = refresh(NOON)
    assert os.path.exists(wrapped.page_file(records['robin']['key']))
    assert 'key' not in records['casey'] and records['casey']['plays'] == 3


def test_a_page_is_redrawn_once_a_day_under_the_same_name(plex):
    key = refresh(NOON)['robin']['key']
    refresh(NOON + timedelta(hours=1))
    assert plex.reads == 2
    assert refresh(NOON + timedelta(hours=24))['robin']['key'] == key
    assert plex.reads == 4


def test_redrawing_keeps_that_it_was_sent(plex):
    refresh(NOON)
    wrapped.mark_sent(2031, 'robin', {'message': 5})
    assert refresh(NOON + timedelta(days=1))['robin']['sent']['message'] == 5


def test_the_artist_of_the_year_is_kept_as_a_picture(plex, monkeypatch):
    monkeypatch.setattr(wrapped, 'picture_reader', lambda server: lambda path, size=0: 'data:image/jpeg;base64,aGVsbG8=')
    record = refresh(NOON)['robin']
    assert record['cover'] and open(wrapped.cover_file(record['key']), 'rb').read() == b'hello'


def test_the_link(monkeypatch):
    assert wrapped.link({'key': 'abc'}) == ''
    monkeypatch.setenv('WRAPPED_PUBLIC_URL', 'https://music.example.test/')
    assert wrapped.link({'key': 'abc'}) == 'https://music.example.test/abc'


# -- serving ---------------------------------------------------------------------------------

@pytest.fixture
def site():
    httpd = wrapped.serve('127.0.0.1', 0)
    yield f'http://127.0.0.1:{httpd.server_address[1]}'
    httpd.shutdown()
    httpd.server_close()


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as answer:
            return answer.status, answer.read().decode(), answer.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(), exc.headers


def test_a_page_is_served_under_its_name_only(site, plex, data):
    key = refresh(NOON)['robin']['key']
    status, body, headers = get(f'{site}/{key}')
    assert status == 200 and 'Zulemo Vark' in body
    assert headers['X-Robots-Tag'] == 'noindex, nofollow' and "default-src 'none'" in headers['Content-Security-Policy']
    (data / 'secret.html').write_text('no')
    for path in ('', '/', f'/{key[:-1]}x', '/wrapped.json', f'/{key}.html', '/../secret', '/..%2fsecret', '/x' * 40):
        assert get(site + path)[0] == 404, path


def test_a_link_is_tried_before_it_is_sent(site, plex):
    key = refresh(NOON)['robin']['key']
    assert wrapped.reachable(f'{site}/{key}')
    assert not wrapped.reachable(f'{site}/{"x" * 32}')


# -- sending -----------------------------------------------------------------------------------

@pytest.fixture
def discord_side(plex, monkeypatch):
    sent, edits = [], []

    class Message:
        id = 101

        async def edit(self, **kwargs):
            edits.append(kwargs)

    class Thread:
        id = 55

        async def send(self, content=None, **kwargs):
            sent.append((content, kwargs))
            return Message()

        async def fetch_message(self, message_id):
            if side.deleted:
                raise discord.NotFound(SimpleNamespace(status=404, reason='gone'), 'gone')
            return Message()

    async def channel():
        return SimpleNamespace(guild=None)

    async def thread(_channel, _member):
        return Thread()
    members = {'robin.disc': SimpleNamespace(mention='<@1>', display_name='Robin'),
               'casey.disc': SimpleNamespace(mention='<@2>', display_name='Casey')}
    monkeypatch.setenv('PLEX_URL', 'http://plex.example.test')
    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING', {'robin.disc': 'robin', 'casey.disc': 'casey'})
    monkeypatch.setattr(discord_bot, '_requests_channel', channel)
    monkeypatch.setattr(discord_bot, '_request_thread', thread)
    monkeypatch.setattr(discord_bot, '_member_for', lambda guild, handle: members.get(handle))
    monkeypatch.setattr(discord_bot, 'requester_server', lambda url, user: None)
    monkeypatch.setattr(discord_bot, 'find_music_section', lambda server: None)
    monkeypatch.setattr(discord_bot.bot, 'get_channel', lambda channel_id: Thread())
    side = SimpleNamespace(sent=sent, edits=edits, deleted=False)
    return side


def tick(now=NOON):
    asyncio.run(discord_bot._send_wrap_ups(now))


def key():
    return wrapped.load()['2031']['robin']['key']


def test_everyone_with_a_year_gets_theirs_once(discord_side):
    tick()
    tick(NOON + timedelta(minutes=30))
    tick(NOON + timedelta(days=2))
    assert [content for content, _ in discord_side.sent] == ['<@1>'] and discord_side.edits == []


def test_the_message_tells_the_year_in_short(discord_side):
    tick()
    embed = discord_side.sent[0][1]['embed']
    text = '\n'.join([embed.title, embed.description] + [f'{f.name}\n{f.value}' for f in embed.fields])
    for needle in ('2031', '252 minutes', '1. Zulemo Vark', '1. Paper Lanterns · Zulemo Vark', 'You were The'):
        assert needle in text, needle


def test_names_are_not_read_as_formatting(discord_side, plex):
    plex.plays['robin'] = [play(f'2031-01-{d:02d}T10:00:00', artist='*Zulemo*', title='_Low_Tide_') for d in range(1, 20)]
    tick()
    assert '\\*Zulemo\\*' in discord_side.sent[0][1]['embed'].fields[0].value


def test_without_a_public_address_the_page_comes_attached(discord_side):
    tick()
    kwargs = discord_side.sent[0][1]
    assert [f.filename for f in kwargs['files']] == ['2031-in-music.html'] and 'view' not in kwargs


def test_with_one_the_link_comes_with_it(discord_side, monkeypatch):
    monkeypatch.setenv('WRAPPED_PUBLIC_URL', 'https://music.example.test')
    monkeypatch.setattr(wrapped, 'reachable', lambda url: True)
    tick()
    kwargs = discord_side.sent[0][1]
    assert kwargs['view'].children[0].url == f'https://music.example.test/{key()}' and kwargs['files'] == []


def test_a_link_that_does_not_work_yet_is_added_to_the_message_later(discord_side, monkeypatch):
    monkeypatch.setenv('WRAPPED_PUBLIC_URL', 'https://music.example.test')
    monkeypatch.setattr(wrapped, 'reachable', lambda url: False)
    tick()
    tick(NOON + timedelta(minutes=30))
    assert len(discord_side.sent) == 1 and 'view' not in discord_side.sent[0][1] and discord_side.edits == []
    monkeypatch.setattr(wrapped, 'reachable', lambda url: True)
    tick(NOON + timedelta(minutes=60))
    tick(NOON + timedelta(minutes=90))
    assert len(discord_side.sent) == 1 and len(discord_side.edits) == 1
    assert discord_side.edits[0]['view'].children[0].url == f'https://music.example.test/{key()}'


def test_the_numbers_are_kept_up_to_date_in_place(discord_side, plex):
    tick()
    plex.plays['robin'] = plex.plays['robin'] + [play('2031-12-31T15:00:00')]
    tick(datetime(2032, 1, 1, 3))
    assert len(discord_side.sent) == 1 and '255 minutes' in discord_side.edits[0]['embed'].description


def test_a_wrap_up_its_reader_deleted_stays_deleted(discord_side, plex):
    tick()
    discord_side.deleted = True
    plex.plays['robin'] = plex.plays['robin'] + [play('2031-12-31T15:00:00')]
    for hours in (24, 25):
        tick(NOON + timedelta(hours=hours))
    assert len(discord_side.sent) == 1 and discord_side.edits == []


@pytest.mark.parametrize('now', [datetime(2031, 11, 20, 12), datetime(2031, 12, 10, 3), datetime(2032, 1, 1, 12)])
def test_nothing_is_sent_out_of_season_or_at_night(discord_side, now):
    tick(now)
    assert discord_side.sent == []


def test_it_can_be_switched_off(discord_side, monkeypatch):
    monkeypatch.setenv('WRAPPED_ENABLED', 'false')
    tick()
    assert discord_side.sent == [] and not os.path.exists(wrapped.folder())


def test_one_listener_s_trouble_is_not_another_s_and_is_tried_again(discord_side, plex, monkeypatch):
    plex.plays['casey'] = year_of_plays()
    real = discord_bot._request_thread

    async def broken_for_robin(channel, member):
        if member.display_name == 'Robin':
            raise RuntimeError('Discord is away')
        return await real(channel, member)
    monkeypatch.setattr(discord_bot, '_request_thread', broken_for_robin)
    tick()
    assert [content for content, _ in discord_side.sent] == ['<@2>']
    monkeypatch.setattr(discord_bot, '_request_thread', real)
    tick(NOON + timedelta(minutes=30))
    assert [content for content, _ in discord_side.sent] == ['<@2>', '<@1>']
