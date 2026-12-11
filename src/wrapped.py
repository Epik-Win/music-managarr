"""The year in music: every listener's own wrap-up, sent in December.

A listener's year is read from Plex's play history (plays synced from a phone
that was offline are in it) and drawn as one page in the style of the yearly
recaps of streaming services: total listening, favourite artists, songs and
albums, the year month by month, the hours they listen at, and what kind of
listener that makes them. The page is a single file with no script and nothing
loaded from elsewhere, so it also opens as a plain file.

Pages are kept in DATA_DIR/wrapped under names nobody can guess; the name is
the only key to a page. With WRAPPED_PUBLIC_URL set, they are served on
WRAPPED_PORT for a reverse proxy. The Discord bot (check_wrapped) sends every
listener theirs, once a year, in their private thread. A page is redrawn every
day until the year is over, so the one that stays covers the whole year.
"""
import base64
import json
import logging
import os
import re
import secrets
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import taste
from text_repair import fix_mojibake

logger = logging.getLogger('musicai.wrapped')

# A page says it is one of these, so the bot can tell that a link really leads to it.
MARK = 'musicai-wrapped'
REDRAW_HOURS = 20
USUAL_SONG_SECONDS = 210.0
_KEY = re.compile(r'^/([A-Za-z0-9_-]{20,64})$')
# What a video's title adds to its song's: "(Official Video)", "[Lyrics]".
_VIDEO_WORDS = re.compile(
    r'\s*[(\[“"][^)\]”"]*\b(?:official\s+(?:music\s+|lyrics?\s+)?(?:video|audio|visuali[sz]er)|music\s+video'
    r'|lyrics?(?:\s+video)?|visuali[sz]er)\b[^)\]”"]*[)\]”"]', re.IGNORECASE)
_NO_ARTIST = {'', 'various artists', 'various', 'unknown artist', '[unknown artist]', '[unknown]'}


def enabled() -> bool:
    return os.environ.get('WRAPPED_ENABLED', 'true').strip().lower() in ('1', 'true', 'yes', 'on')


def public_url() -> str:
    """Where the pages are reached from outside; empty when they aren't."""
    return os.environ.get('WRAPPED_PUBLIC_URL', '').strip().rstrip('/')


def port() -> int:
    return int(os.environ.get('WRAPPED_PORT', '').strip() or 8890)


def min_plays() -> int:
    """Fewer plays than this in the year make no wrap-up."""
    return int(os.environ.get('WRAPPED_MIN_PLAYS', '').strip() or 10)


def year_due(now: datetime) -> Optional[int]:
    """The year whose wrap-ups are drawn now: this one in December, the one
    just over in the first two days of January."""
    if now.month == 12:
        return now.year
    if now.month == 1 and now.day <= 2:
        return now.year - 1
    return None


def may_send(now: datetime) -> bool:
    """Wrap-ups are sent in December, during the day."""
    return now.month == 12 and 10 <= now.hour < 21


# -- the year's plays -------------------------------------------------------------

@dataclass(frozen=True)
class Play:
    when: datetime                  # local time
    artist: str
    title: str
    album: str = ''
    seconds: float = 0.0            # 0 when the song's length isn't known
    released: int = 0               # the album's year
    genres: Tuple[str, ...] = ()
    cover: str = ''                 # Plex picture paths
    portrait: str = ''


class Library:
    """What the music library knows of the songs played: lengths, albums,
    genres and pictures. Plex's history keeps only names for a song that has
    since been moved or deleted; a moved one is found again by its names."""

    def __init__(self, section):
        self.tracks, self.by_name, self.portraits = {}, {}, {}
        for track in section.searchTracks():
            self.tracks[str(track.ratingKey)] = track
            for artist in (track.grandparentTitle, getattr(track, 'originalTitle', None)):
                if artist:
                    self.by_name.setdefault(taste.song_key(artist, track.title), track)
            if track.grandparentTitle and getattr(track, 'grandparentThumb', None):
                self.portraits.setdefault(taste.artist_key(track.grandparentTitle), track.grandparentThumb)
        self.released = {str(a.ratingKey): int(a.year) for a in section.albums() if getattr(a, 'year', None)}
        self.genres = {str(a.ratingKey): tuple(g.tag for g in getattr(a, 'genres', None) or [])
                       for a in section.all()}

    def find(self, key, artist: str, title: str):
        return self.tracks.get(str(key)) or self.by_name.get(taste.song_key(artist, title))


def _plain(name: Optional[str]) -> str:
    """A name as shown: garbled letters repaired, a video's words taken off."""
    name = fix_mojibake((name or '').strip())
    return _VIDEO_WORDS.sub('', name).strip() or name


def _artist_of(item) -> str:
    """Who performs a song: the album's artist, or the song's own on an album
    of various artists."""
    name = _plain(getattr(item, 'grandparentTitle', None))
    if name.casefold() in _NO_ARTIST:
        name = _plain(getattr(item, 'originalTitle', None))
    return '' if name.casefold() in _NO_ARTIST else name


def read_plays(server, section, accounts: Set[int], year: int, library: Library) -> List[Play]:
    """Every song these accounts played in the year, oldest first. Only the
    server owner can read the history, so `server` is the admin's connection."""
    start, end = datetime(year, 1, 1), datetime(year + 1, 1, 1)
    plays = []
    for item in server.history(maxresults=200000, mindate=start, librarySectionID=section.key):
        when = getattr(item, 'viewedAt', None)
        if (int(getattr(item, 'accountID', 0) or 0) not in accounts or getattr(item, 'type', 'track') != 'track'
                or when is None or not start <= when < end):
            continue
        track = library.find(item.ratingKey, _artist_of(item), _plain(item.title))
        source = track if track is not None else item
        artist, title = _artist_of(source) or _artist_of(item), _plain(source.title or item.title)
        if not artist or not title:
            continue
        plays.append(Play(
            when=when, artist=artist, title=title, album=_plain(source.parentTitle),
            seconds=(getattr(track, 'duration', None) or 0) / 1000 if track is not None else 0.0,
            released=library.released.get(str(track.parentRatingKey), 0) if track is not None else 0,
            genres=library.genres.get(str(track.grandparentRatingKey), ()) if track is not None else (),
            cover=(getattr(track, 'parentThumb', None) or getattr(track, 'thumb', None) or '')
            if track is not None else '',
            portrait=library.portraits.get(taste.artist_key(artist), '')))
    plays.sort(key=lambda p: p.when)
    return _without_doubles(plays)


def _without_doubles(plays: Sequence[Play]) -> List[Play]:
    """The plays without those Plex recorded twice: the same song again within
    seconds of itself."""
    last: Dict[tuple, datetime] = {}
    kept = []
    for play in plays:
        song = taste.song_key(play.artist, play.title)
        if song not in last or (play.when - last[song]).total_seconds() >= 30:
            kept.append(play)
        last[song] = play.when
    return kept


# -- what the year was like ---------------------------------------------------------

class _Tally:
    """Plays of one song, album or artist, whatever the spellings it goes by."""

    def __init__(self):
        self.plays, self.seconds = 0, 0.0
        self.names, self.pictures, self.songs = Counter(), Counter(), set()
        self.first: Optional[Play] = None

    def add(self, play: Play, name, picture: str, seconds: float) -> None:
        self.plays += 1
        self.seconds += seconds
        self.names[name] += 1
        self.songs.add(taste.song_key(play.artist, play.title))
        if picture:
            self.pictures[picture] += 1
        if self.first is None or play.when < self.first.when:
            self.first = play

    @property
    def name(self):
        return self.names.most_common(1)[0][0]

    @property
    def picture(self) -> str:
        return self.pictures.most_common(1)[0][0] if self.pictures else ''


def _ranked(tallies: Iterable[_Tally]) -> List[_Tally]:
    return sorted(tallies, key=lambda t: (-t.plays, -t.seconds, str(t.name)))


def _longest_streak(days: Sequence[date]) -> Tuple[int, Optional[date], Optional[date]]:
    """The longest run of days in a row, with its first and last day."""
    best, run_start, previous = (0, None, None), None, None
    for day in sorted(set(days)):
        if previous is None or day - previous != timedelta(days=1):
            run_start = day
        length = (day - run_start).days + 1
        if length > best[0]:
            best = (length, run_start, day)
        previous = day
    return best


def listener_kind(plays: Sequence[Play], songs: int, artists: int, top_share: float,
                  streak: int = 0) -> Tuple[str, str, str]:
    """What kind of listener the year shows: an icon, a name and why. The trait
    furthest past what is usual wins."""
    n = len(plays)
    night = sum(p.when.hour >= 22 or p.when.hour < 5 for p in plays) / n
    early = sum(5 <= p.when.hour < 9 for p in plays) / n
    weekend = sum(p.when.weekday() >= 5 for p in plays) / n
    again = n / songs
    variety = artists / n
    traits = [
        (night / 0.30, '🦉', 'The Night Owl', f'{night:.0%} of your plays came after 10 at night.'),
        (early / 0.25, '🌅', 'The Early Bird', f'{early:.0%} of your plays came before 9 in the morning.'),
        (weekend / 0.45, '🎉', 'The Weekender', f'{weekend:.0%} of your plays fell on a Saturday or a Sunday.'),
        (top_share / 0.20, '💖', 'The Superfan', f'{top_share:.0%} of your plays went to a single artist.'),
        (streak / 21, '🏃', 'The Marathoner', f'{streak} days in a row with music, not one missed.'),
        (again / 5, '🔁', 'The Repeater', f'You played each song {again:.0f} times on average. When you love it, you stay.'),
        (variety / 0.30 if n >= 50 else 0, '🧭', 'The Explorer', f'{artists:,} different artists in {n:,} plays. You like to look around.'),
    ]
    strength, icon, name, why = max(traits)
    if strength < 1:
        return '🎧', 'The All-Rounder', 'Any hour, any day, old favourites and new finds alike.'
    return icon, name, why


def summarise(plays: Sequence[Play], year: int, asked: Iterable[Tuple[str, str]] = ()) -> dict:
    """The year in numbers, from its plays (at least one, oldest first).
    `asked` are the (artist, title) of songs the listener requested."""
    lengths = [p.seconds for p in plays if p.seconds > 0]
    usual = sum(lengths) / len(lengths) if lengths else USUAL_SONG_SECONDS
    songs, albums, artists = defaultdict(_Tally), defaultdict(_Tally), defaultdict(_Tally)
    months, hours, weekdays = [0.0] * 12, [0] * 24, [0] * 7
    by_day, by_month, day_songs = defaultdict(list), defaultdict(Counter), Counter()
    genres, decades = Counter(), Counter()
    total = 0.0
    for p in plays:
        seconds = p.seconds or usual
        total += seconds
        artist, song = taste.artist_key(p.artist), taste.song_key(p.artist, p.title)
        artists[artist].add(p, p.artist, p.portrait or p.cover, seconds)
        songs[song].add(p, (p.title, p.artist), p.cover, seconds)
        if p.album:
            albums[artist, p.album.casefold()].add(p, (p.album, p.artist), p.cover, seconds)
        months[p.when.month - 1] += seconds / 60
        hours[p.when.hour] += 1
        weekdays[p.when.weekday()] += 1
        by_day[p.when.date()].append((p, seconds))
        by_month[p.when.month][artist] += 1
        day_songs[p.when.date(), song] += 1
        genres.update(set(p.genres))
        if p.released:
            decades[p.released // 10 * 10] += 1

    top_songs, top_artists = _ranked(songs.values()), _ranked(artists.values())
    # A single is the song it holds: an album counts once two of its songs were played.
    top_albums = _ranked(t for t in albums.values() if len(t.songs) >= 2)
    n = len(plays)
    big_day = max(by_day, key=lambda d: (sum(s for _p, s in by_day[d]), d))
    streak, streak_from, streak_to = _longest_streak(list(by_day))
    (repeat_day, repeat_song), repeat_count = max(day_songs.items(), key=lambda kv: (kv[1], kv[0][0]))
    asked_songs = [songs[k] for k in {taste.song_key(a, t) for a, t in asked} if k in songs]

    def entry(tally: _Tally) -> dict:
        name = tally.name
        title, artist = name if isinstance(name, tuple) else (name, '')
        return {'name': title, 'artist': artist, 'plays': tally.plays, 'minutes': round(tally.seconds / 60),
                'picture': tally.picture, 'first': tally.first.when.date()}

    return {
        'year': year, 'plays': n, 'minutes': round(total / 60), 'songs': len(songs), 'artists': len(artists),
        'days': len(by_day), 'from': plays[0].when.date(), 'to': plays[-1].when.date(),
        'top_artists': [entry(t) for t in top_artists[:5]],
        'top_songs': [entry(t) for t in top_songs[:5]],
        'top_albums': [entry(t) for t in top_albums[:5]],
        'covers': list(dict.fromkeys(t.picture for t in top_songs if t.picture))[:12],
        'months': [round(m) for m in months],
        'month_artists': [dict(entry(artists[key]), month=month, plays=count)
                          for month, counts in sorted(by_month.items())
                          for key, count in [max(counts.items(), key=lambda kv: (kv[1], artists[kv[0]].plays))]
                          if count >= 3],
        'hours': hours, 'weekdays': weekdays,
        'first_play': {'name': plays[0].title, 'artist': plays[0].artist, 'day': plays[0].when.date()},
        'big_day': {'day': big_day, 'plays': len(by_day[big_day]),
                    'minutes': round(sum(s for _p, s in by_day[big_day]) / 60)},
        'streak': {'days': streak, 'from': streak_from, 'to': streak_to},
        'repeat': dict(entry(songs[repeat_song]), plays=repeat_count, day=repeat_day),
        'genres': [(g, c / n) for g, c in genres.most_common(5)],
        'decade': (lambda d, c: {'name': f'{d}s', 'share': c / sum(decades.values())})(*decades.most_common(1)[0])
        if decades else None,
        'asked': {'plays': sum(t.plays for t in asked_songs), 'songs': len(asked_songs),
                  'best': entry(_ranked(asked_songs)[0])} if asked_songs else None,
        'kind': listener_kind(plays, len(songs), len(artists), top_artists[0].plays / n, streak),
    }


# -- the page -------------------------------------------------------------------------

def picture_reader(server) -> Callable[[str, int], str]:
    """Plex's pictures, sized down, as data the page carries itself."""
    cache: Dict[Tuple[str, int], str] = {}

    def picture(path: str, size: int = 300) -> str:
        if not path:
            return ''
        if (path, size) not in cache:
            cache[path, size] = ''
            try:
                answer = server._session.get(
                    server.url('/photo/:/transcode'), timeout=20, headers=server._headers(),
                    params={'url': path, 'width': size, 'height': size, 'minSize': 1, 'upscale': 1, 'quality': 80})
                answer.raise_for_status()
                kind = answer.headers.get('Content-Type', '').split(';')[0]
                if kind in ('image/jpeg', 'image/png', 'image/webp'):
                    cache[path, size] = f'data:{kind};base64,' + base64.b64encode(answer.content).decode()
            except Exception as exc:
                logger.debug(f"Picture {path} not read: {exc}")
        return cache[path, size]
    return picture


def _day(value: date) -> str:
    return f'{value:%B} {value.day}'


def _hour(hour: int) -> str:
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


def _duration(minutes: int) -> str:
    """Minutes in words: "9 days and 20 hours", "3 hours and 5 minutes"."""
    days, hours, rest = minutes // 1440, minutes % 1440 // 60, minutes % 60
    parts = [(days, 'day'), (hours, 'hour')] if days else [(hours, 'hour'), (rest, 'minute')]
    words = [f"{n} {unit}{'' if n == 1 else 's'}" for n, unit in parts if n]
    return ' and '.join(words) or 'a moment'


def render(summary: dict, name: str, picture: Callable[[str, int], str] = lambda path, size=0: '') -> str:
    """The wrap-up page."""
    import jinja2
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.dirname(os.path.abspath(__file__))),
                             autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.filters.update(day=_day, hour=_hour, duration=_duration,
                       number=lambda n: f'{n:,}', percent=lambda share: f'{share:.0%}')
    weekday = max(range(7), key=lambda d: summary['weekdays'][d])
    return env.get_template('wrapped.html').render(
        s=summary, name=name, picture=picture, mark=MARK,
        month_names=['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
                     'October', 'November', 'December'],
        peak_month=max(range(12), key=lambda m: summary['months'][m]),
        peak_hour=max(range(24), key=lambda h: summary['hours'][h]),
        peak_weekday=['Mondays', 'Tuesdays', 'Wednesdays', 'Thursdays', 'Fridays', 'Saturdays', 'Sundays'][weekday]).strip()


# -- the pages on disk -----------------------------------------------------------------

def folder() -> str:
    return os.path.join(os.environ.get('DATA_DIR', '/app/data'), 'wrapped')


def _state_file() -> str:
    return os.path.join(folder(), 'wrapped.json')


def load() -> Dict[str, Dict[str, dict]]:
    """{year: {Plex user: their record: the page's key, when it was last drawn,
    the year in short, and the message it was sent in}}"""
    try:
        with open(_state_file(), encoding='utf-8') as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.tmp', 'w', encoding='utf-8') as fh:
        fh.write(text)
    os.replace(path + '.tmp', path)


def _update(year: int, user: str, **fields) -> dict:
    state = load()
    record = state.setdefault(str(year), {}).setdefault(user, {})
    record.update(fields)
    _write(_state_file(), json.dumps(state, indent=1))
    return record


def page_file(key: str) -> str:
    return os.path.join(folder(), f'{key}.html')


def cover_file(key: str) -> str:
    """The picture shown with the message: the artist of the year."""
    return os.path.join(folder(), f'{key}.jpg')


def _save_cover(key: str, data: str) -> bool:
    """Keep a picture the page carries as a file of its own."""
    if not data.startswith('data:image/jpeg;base64,'):
        return False
    with open(cover_file(key), 'wb') as fh:
        fh.write(base64.b64decode(data.split(',', 1)[1]))
    return True


def link(record: dict) -> str:
    """The page's public address, or '' when pages aren't reached from outside."""
    return f"{public_url()}/{record['key']}" if public_url() and record.get('key') else ''


def mark_sent(year: int, user: str, sent: dict) -> None:
    """Remember the message a listener's wrap-up is in, and what it shows."""
    _update(year, user, sent=sent)


def refresh(year: int, listeners: Dict[str, str], admin: str, connect: Callable, now: datetime) -> Dict[str, dict]:
    """Draw the year's pages that are missing or a day old, for `listeners`
    ({Plex user: the name on their page}). `connect()` gives the admin's Plex
    connection and the music section. Returns every listener's record; one
    without a key played too little for a wrap-up."""
    def due(user: str) -> bool:
        checked = records.get(user, {}).get('checked')
        return not checked or now - datetime.fromisoformat(checked) >= timedelta(hours=REDRAW_HOURS)

    records = load().get(str(year), {})
    waiting = [user for user in listeners if due(user)]
    if waiting:
        server, section = connect()
        library, picture = Library(section), picture_reader(server)
        for user in waiting:
            accounts = taste.account_ids(server, user, user.casefold() == admin.casefold())
            plays = read_plays(server, section, accounts, year, library)
            checked = now.isoformat(timespec='seconds')
            if len(plays) < min_plays():
                _update(year, user, checked=checked, plays=len(plays))
                logger.info(f"🎁 {user}: {len(plays)} play(s) in {year}, too few for a wrap-up")
                continue
            summary = summarise(plays, year, [(a, t) for a, t, _file in taste.requested_songs(user)])
            key = records.get(user, {}).get('key') or secrets.token_urlsafe(24)
            _write(page_file(key), render(summary, listeners[user], picture))
            best = summary['top_artists']
            _update(year, user, checked=checked, key=key, plays=len(plays), minutes=summary['minutes'],
                    songs=summary['songs'], artists=summary['artists'], kind=summary['kind'],
                    top_artists=[a['name'] for a in best],
                    top_songs=[(t['name'], t['artist']) for t in summary['top_songs']],
                    cover=_save_cover(key, picture(best[0]['picture'], 520)))
            logger.info(f"🎁 {user}: {year} wrap-up drawn from {len(plays)} plays")
    records = load().get(str(year), {})
    return {user: records[user] for user in listeners if user in records}


# -- serving the pages --------------------------------------------------------------------

class _Pages(BaseHTTPRequestHandler):
    """A page for its exact name, nothing for anything else."""
    server_version, sys_version, timeout = 'MusicAI', '', 15

    def _answer(self, with_body: bool) -> None:
        found = _KEY.match(self.path.split('?', 1)[0])
        body = None
        if found:
            try:
                with open(page_file(found.group(1)), 'rb') as fh:
                    body = fh.read()
            except OSError:
                pass
        status = 200 if body is not None else 404
        body = body if body is not None else b'Not found'
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8' if status == 200 else 'text/plain')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'private, no-cache')
        self.send_header('X-Robots-Tag', 'noindex, nofollow')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy',
                         "default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        if with_body:
            self.wfile.write(body)

    def do_GET(self):
        self._answer(True)

    def do_HEAD(self):
        self._answer(False)

    def log_message(self, *args):
        pass


def serve(address: str = '0.0.0.0', on_port: Optional[int] = None) -> ThreadingHTTPServer:
    """Serve the pages from a thread of this process."""
    httpd = ThreadingHTTPServer((address, port() if on_port is None else on_port), _Pages)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, name='wrapped-pages', daemon=True).start()
    return httpd


def reachable(url: str) -> bool:
    """Whether a page's public address leads to the page, so that no dead link
    is shown. Asked directly, then through METADATA_PROXY: a site may refuse a
    VPN's addresses."""
    import requests
    proxy = os.environ.get('METADATA_PROXY', '').strip()
    for proxies in ({}, {'http': proxy, 'https': proxy}) if proxy else ({},):
        try:
            answer = requests.get(url, timeout=20, proxies=proxies)
            if answer.status_code == 200 and MARK in answer.text[:2000]:
                return True
        except requests.RequestException as exc:
            logger.debug(f"Wrap-up page not reached: {exc}")
    return False
