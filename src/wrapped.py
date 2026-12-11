"""The year in music: every listener's wrap-up of their year.

A listener's year is read from Plex's play history (plays synced from a phone
that was offline are in it) and told as a full-screen story in the style of
the yearly recaps of streaming services: total listening, favourite songs,
artists and albums, the year month by month, the hours they listen at, what
kind of listener that makes them, with clips of their own songs playing.

In December everyone's year is read again every day, until it is over, so what
stays covers the whole year. Every page has a key nobody can guess, and its
link, the site's address followed by the key, is the only way to it:
wrapped_site.py answers nothing to anything else, and asks whoever has the
link to sign in with Plex. The Discord bot (check_wrapped) sends every listener
their link once, in their private thread.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import taste
from text_repair import fix_mojibake

logger = logging.getLogger('musicai.wrapped')

# A page says it is one of these, so the bot can tell that the link really leads to the site.
MARK = 'musicai-wrapped'
REDRAW_HOURS = 20
USUAL_SONG_SECONDS = 210.0
# What a video's title adds to its song's: "(Official Video)", "[Lyrics]".
_VIDEO_WORDS = re.compile(
    r'\s*[(\[“"][^)\]”"]*\b(?:official\s+(?:music\s+|lyrics?\s+)?(?:video|audio|visuali[sz]er)|music\s+video'
    r'|lyrics?(?:\s+video)?|visuali[sz]er)\b[^)\]”"]*[)\]”"]', re.IGNORECASE)
_NO_ARTIST = {'', 'various artists', 'various', 'unknown artist', '[unknown artist]', '[unknown]'}


def public_url() -> str:
    """The site's address; without one there are no wrap-ups."""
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
    """People are told in December, during the day."""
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
    file: str = ''                  # the song's file, '' when it is gone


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
            portrait=library.portraits.get(taste.artist_key(artist), ''),
            file=taste.file_of(track) if track is not None else ''))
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
        self.names, self.pictures, self.files, self.songs = Counter(), Counter(), Counter(), set()
        self.first: Optional[Play] = None

    def add(self, play: Play, name, picture: str, seconds: float) -> None:
        self.plays += 1
        self.seconds += seconds
        self.names[name] += 1
        self.songs.add(taste.song_key(play.artist, play.title))
        if picture:
            self.pictures[picture] += 1
        if play.file:
            self.files[play.file] += 1
        if self.first is None or play.when < self.first.when:
            self.first = play

    @property
    def name(self):
        return self.names.most_common(1)[0][0]

    @property
    def picture(self) -> str:
        return self.pictures.most_common(1)[0][0] if self.pictures else ''

    @property
    def best_files(self) -> List[str]:
        """The files played most: an artist's first few songs."""
        return [file for file, _count in self.files.most_common(5)]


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
                'picture': tally.picture, 'files': tally.best_files, 'first': tally.first.when.date()}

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
                    params={'url': path, 'width': size, 'height': size, 'minSize': 1, 'upscale': 1, 'quality': 85})
                answer.raise_for_status()
                kind = answer.headers.get('Content-Type', '').split(';')[0]
                if kind in ('image/jpeg', 'image/png', 'image/webp'):
                    cache[path, size] = f'data:{kind};base64,' + base64.b64encode(answer.content).decode()
            except Exception as exc:
                logger.debug(f"Picture {path} not read: {exc}")
        return cache[path, size]
    return picture


def _day(value) -> str:
    value = date.fromisoformat(value) if isinstance(value, str) else value
    return f'{value:%B} {value.day}'


def _hour(hour: int) -> str:
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


def _duration(minutes: int) -> str:
    """Minutes in words: "9 days and 20 hours", "3 hours and 5 minutes"."""
    days, hours, rest = minutes // 1440, minutes % 1440 // 60, minutes % 60
    parts = [(days, 'day'), (hours, 'hour')] if days else [(hours, 'hour'), (rest, 'minute')]
    words = [f"{n} {unit}{'' if n == 1 else 's'}" for n, unit in parts if n]
    return ' and '.join(words) or 'a moment'


WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'wrapped_web')


def render(summary: dict, name: str, picture: Callable[[str, int], str] = lambda path, size=0: '',
           clips: Iterable[str] = ()) -> str:
    """The wrap-up page. `clips` are the songs it can play."""
    import jinja2
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(WEB), autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.filters.update(day=_day, hour=_hour, duration=_duration,
                       number=lambda n: f'{n:,}', percent=lambda share: f'{share:.0%}')
    weekday = max(range(7), key=lambda d: summary['weekdays'][d])
    return env.get_template('story.html').render(
        s=summary, name=name, picture=picture, mark=MARK, clips=set(clips),
        month_names=['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
                     'October', 'November', 'December'],
        peak_month=max(range(12), key=lambda m: summary['months'][m]),
        peak_hour=max(range(24), key=lambda h: summary['hours'][h]),
        peak_weekday=['Mondays', 'Tuesdays', 'Wednesdays', 'Thursdays', 'Fridays', 'Saturdays', 'Sundays'][weekday]).strip()


def keep(path: str, summary: dict, name: str, picture: Callable[[str, int], str], clips: Iterable[str]) -> None:
    """Keep what a page tells, with the pictures it shows."""
    pictures: Dict[str, Dict[str, str]] = defaultdict(dict)

    def shown(source: str, size: int) -> str:
        data = picture(source, size)
        if data:
            pictures[source][str(size)] = data
        return data
    render(summary, name, shown, clips)
    _write(path, json.dumps({'summary': summary, 'name': name, 'clips': sorted(clips), 'pictures': pictures},
                            default=lambda day: day.isoformat()))


def page_of(record: dict) -> str:
    """A listener's page, drawn from what was kept of their year, so that it
    always goes with the site it is seen on."""
    with open(in_folder(record['page']), encoding='utf-8') as fh:
        kept = json.load(fh)

    def picture(source: str, size: int = 0) -> str:
        sizes = kept['pictures'].get(source, {})
        return sizes.get(str(size)) or next(iter(sizes.values()), '')
    return render(kept['summary'], kept['name'], picture, kept['clips'])


# -- the songs it plays -------------------------------------------------------------

CLIP_SECONDS = 28


def songs_to_play(summary: dict) -> Dict[str, str]:
    """{slot: file} of the songs heard during the story: the most played ones,
    and one by the artist of the year that isn't among them if there is one."""
    files = [song['files'][0] for song in summary['top_songs'] if song['files']]
    slots = dict(zip(('first', 'second', 'third'), files))
    star = summary['top_artists'][0]['files']
    if star:
        slots['artist'] = next((file for file in star if file not in slots.values()), star[0])
    return slots


def cut_clip(source: str, seconds: float, target: str) -> bool:
    """A stretch of a song from past its opening, faded in and out."""
    start = max(0.0, min(seconds * 0.35, seconds - CLIP_SECONDS)) if seconds else 0.0
    try:
        subprocess.run(
            ['ffmpeg', '-nostdin', '-loglevel', 'error', '-y', '-ss', f'{start:.2f}', '-t', str(CLIP_SECONDS), '-i', source,
             '-map', '0:a:0', '-map_metadata', '-1', '-ac', '2', '-b:a', '112k',
             '-af', f'afade=t=in:d=0.8,afade=t=out:st={CLIP_SECONDS - 2.5}:d=2.5', '-f', 'mp3', target + '.tmp'],
            check=True, timeout=90)
        os.replace(target + '.tmp', target)
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(f"🎁 No clip of {os.path.basename(source)}: {exc}")
        return False


def _cut_clips(summary: dict, lengths: Dict[str, float]) -> Dict[str, str]:
    """{slot: file name in the folder} of the clips, cut where missing."""
    clips = {}
    for slot, source in songs_to_play(summary).items():
        name = hashlib.sha256(source.encode()).hexdigest()[:24] + '.mp3'
        target = os.path.join(folder(), name)
        os.makedirs(folder(), exist_ok=True)
        if os.path.exists(target) or cut_clip(source, lengths.get(source, 0), target):
            clips[slot] = name
    return clips


# -- the pages on disk -----------------------------------------------------------------

def folder() -> str:
    return os.path.join(os.environ.get('DATA_DIR', '/app/data'), 'wrapped')


def _state_file() -> str:
    return os.path.join(folder(), 'wrapped.json')


def load() -> Dict[str, Dict[str, dict]]:
    """{year: {Plex user: their record: their plex.tv account, when the page
    was last drawn, its key, its file and its songs', and whether they were told}}"""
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


def in_folder(name: str) -> str:
    return os.path.join(folder(), os.path.basename(name))


def of_key(key: str) -> Optional[dict]:
    """The record a key opens, None when it opens nothing."""
    found = None
    for records in load().values():
        for record in records.values():
            if record.get('key') and hmac.compare_digest(record['key'].encode(), key.encode()):
                found = record
    return found


def link(record: dict) -> str:
    """The only way to a listener's page."""
    return f"{public_url()}/{record['key']}/"


def mark_sent(year: int, user: str, sent: dict) -> None:
    """Remember the message a listener was told in."""
    _update(year, user, sent=sent)


def _plex_accounts(server, admin: str) -> Dict[str, int]:
    """{name: plex.tv account id} of the server's owner and everyone it is shared with."""
    owner = server.myPlexAccount()
    ids = {}
    for person in owner.users():
        for name in (person.title, person.username):
            if name:
                ids[name.casefold()] = int(person.id)
    ids[admin.casefold()] = int(owner.id)
    return ids


def refresh(year: int, listeners: Dict[str, str], admin: str, connect: Callable, now: datetime) -> Dict[str, dict]:
    """Draw the year's pages that are missing or a day old, for `listeners`
    ({Plex user: the name on their page}). `connect()` gives the admin's Plex
    connection and the music section. Returns every listener's record; one
    without a page and its key played too little for a wrap-up."""
    def due(user: str) -> bool:
        checked = records.get(user, {}).get('checked')
        return not checked or now - datetime.fromisoformat(checked) >= timedelta(hours=REDRAW_HOURS)

    records = load().get(str(year), {})
    waiting = [user for user in listeners if due(user)]
    if waiting:
        server, section = connect()
        library, picture, plex_ids = Library(section), picture_reader(server), _plex_accounts(server, admin)
        for user in waiting:
            accounts = taste.account_ids(server, user, user.casefold() == admin.casefold())
            plays = read_plays(server, section, accounts, year, library)
            fields = {'checked': now.isoformat(timespec='seconds'), 'plays': len(plays),
                      'account': plex_ids.get(user.casefold())}
            if len(plays) < min_plays():
                _update(year, user, **fields)
                logger.info(f"🎁 {user}: {len(plays)} play(s) in {year}, too few for a wrap-up")
                continue
            summary = summarise(plays, year, [(a, t) for a, t, _file in taste.requested_songs(user)])
            clips = _cut_clips(summary, {p.file: p.seconds for p in plays if p.file})
            page = hashlib.sha256(f'{year}/{user}'.encode()).hexdigest()[:24] + '.json'
            keep(in_folder(page), summary, listeners[user], picture, clips)
            _update(year, user, page=page, clips=clips, **fields)
            logger.info(f"🎁 {user}: {year} wrap-up drawn from {len(plays)} plays, with {len(clips)} song(s)")
    for user, record in load().get(str(year), {}).items():
        if record.get('page') and not record.get('key'):
            _update(year, user, key=secrets.token_urlsafe(32))
    records = load().get(str(year), {})
    return {user: records[user] for user in listeners if user in records}
