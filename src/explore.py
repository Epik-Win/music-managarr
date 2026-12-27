""""Explore Different Taste": now and then, one song of a kind of music a
listener has hardly tried, that there is good reason to think they will love.

Every other pick follows what a listener already loves, so a kind of music
they never gave a chance stays away for good. This playlist gives it one, but
only with a song worth it: most nights may well bring nothing.

**Which kinds** (`survey`). Every song belongs to one kind of music (KINDS), by
the genres Plex lists for its album, else its artist. A kind they like many
songs of is theirs already; one they tried TRIES songs of without taking to it
is left alone; the others are open.

**Which song** (`ideas`). The songs they love, of any kind, are looked up in
YouTube Music's song radio, which is made from what people play together. A song
of an open kind is taken only when all of this holds:

- songs by at least VOTES artists they love lead to it. On real listening,
  songs found this way were loved nearly twice as often as others, while
  sounding alike (Plex's sonic analysis) and being well known said nothing;
- Deezer lists it as that kind, and as none of the kinds they already like
  (pop and rock aside, which Deezer adds to much blues and country);
- the same goes for most of what its artist is known for: one odd label does not
  make a rock band "world music";
- they never heard it, and never turned down the song or its artist.

The song most loved artists lead to goes first. It may be in the library
already; if not, it is downloaded. What YouTube Music and Deezer answered is
kept for a while (`Lookups`), for every listener.

**How it fills.** At most one song a night, SIZE waiting at most, and each stays
until they have listened to it. A song they love leads to others of its kind;
one they skip or take out counts against its kind.

The metadata daemon looks for songs once a day (`refresh`) and leaves them in
DATA_DIR/explore.json; the Discord bot, which has the downloader, takes the
first that works (`due`, `settled`).
"""
from __future__ import annotations

import logging
import os
import random
import re
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import groupby
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

import taste

logger = logging.getLogger('musicai.explore')

SIZE = max(1, int(taste._env_float('EXPLORE_SIZE', 12)))
VOTES = max(1, int(taste._env_float('EXPLORE_VOTES', 3)))
KNOWN_SONGS = 20                  # songs of a kind they like now that make it theirs, whatever else they like
TRIES = 5                         # songs tried before a kind can be left alone
TOOK_TO = 0.3                     # ... when fewer than about this share of them were liked
SEEDS_PER_ARTIST = 3
RADIOS_A_NIGHT = 320              # loved songs looked up a night at most
RADIO_DAYS = 7                    # a radio plays other songs every time, so it is asked again after this long
CHECKED = 250                     # songs asked Deezer about a night
ARTIST_DAYS = 45                  # how long an artist's kinds of music are remembered
TOO_FAST = 4                      # Deezer's error code past its limit
IDEAS = 3                         # songs kept for the night, in case one can't be downloaded
KNOWN_FOR = 6                     # songs an artist is known for that are looked at
AT_ONCE = 4                       # lookups side by side
DEEZER_PAUSE = 0.12               # Deezer answers 50 questions in 5 seconds
OUT_KEPT = 200

# (kind, how the description names it, what a word of a genre starts with). A
# genre is read part by part ("Rap/Hip Hop"), each part tried against the
# kinds in this order. "International" alone is world music (Plex),
# "International Pop" is pop (Deezer). Only kinds that both Plex's and Deezer's genres tell
# apart are here: metal is "Pop/Rock" to Plex, so nobody can be said not to
# have tried it.
KINDS = (
    ('Jazz', 'jazz', ('jazz', 'swing', 'bebop', 'vocal', 'easy listening', 'lounge')),
    ('Blues', 'blues', ('blues',)),
    ('Country', 'country', ('country', 'bluegrass', 'americana')),
    ('Folk', 'folk', ('folk',)),
    ('Latin', 'Latin', ('latin', 'reggaeton', 'salsa', 'cumbia', 'bossa', 'samba', 'tango', 'bachata')),
    ('Reggae', 'reggae', ('reggae', 'dancehall', 'ska')),
    ('World', 'world music', ('international$', 'world', 'african', 'afro', 'asian', 'k-pop', 'j-pop', 'indian',
                              'arab', 'celtic', 'brazil', 'chanson')),
    ('Soul & R&B', 'soul and R&B', ('r&b', 'rnb', 'soul', 'funk', 'disco', 'motown')),
    ('Soundtracks', 'soundtracks', ('film', 'game', 'score', 'soundtrack', 'stage', 'musical')),
    ('Classical', 'classical', ('classical', 'opera', 'orchestral', 'new age', 'avant-garde', 'baroque')),
    ('Electronic', 'electronic', ('electro', 'dance', 'house', 'techno', 'trance', 'edm', 'dubstep', 'drum', 'ambient')),
    ('Rap', 'rap', ('rap', 'hip hop', 'hip-hop', 'hiphop', 'trap', 'grime', 'drill')),
    ('Pop & rock', 'pop and rock', ('pop', 'rock', 'alternative', 'metal', 'punk', 'grunge', 'indie')),
)
WORDS = {name: words for name, words, _g in KINDS}
BROAD = 'Pop & rock'              # a label Deezer adds to other kinds
_READ = [(name, re.compile(r'\b(?:' + '|'.join(starts) + ')')) for name, _w, starts in KINDS]
_NEVER = re.compile(r'\b(?:holiday|christmas|religious|gospel|christian|worship|child|kids|comedy|spoken|audiobook)')
_JOINT = re.compile(r'\s*[,;/&]\s*|\s+(?:x|and|with|feat\.?|ft\.?|featuring)\s+', re.IGNORECASE)
_SEASONAL = re.compile(r"\b(?:christmas|x-?mas|santa|no[eë]l|navidad|jingle|mistletoe|reindeer|sleigh|snowman|"
                       r"let it snow|most wonderful time|winter wonderland|silent night|holy night)\b", re.IGNORECASE)


def enabled() -> bool:
    return os.environ.get('ENABLE_EXPLORE_PLAYLIST', 'true').strip().lower() not in ('0', 'false', 'no', 'off')


def playlist_name() -> str:
    return os.environ.get('EXPLORE_PLAYLIST_NAME', '').strip() or 'Explore Different Taste'


# -- kinds of music ------------------------------------------------------------------

def kind_of(genres: Iterable[str]) -> Optional[str]:
    """The kind of music of a song with these genres, the first that names one."""
    for genre in genres or ():
        for part in re.split(r'[/,;|]', str(genre or '').casefold()):
            for name, words in _READ:
                if words.search(part.strip()):
                    return name
    return None


def _can_be_offered(title: str, genres: Iterable[str] = ()) -> bool:
    from discography import is_other_version
    return not (any(_NEVER.search(str(g).casefold()) for g in genres) or _SEASONAL.search(title) or is_other_version(title))


@dataclass
class Kind:
    name: str
    tried: int = 0                # songs of it they heard, skipped, rated or took out of the playlist
    took: int = 0                 # ... they took to
    likes: int = 0                # songs of it they like now
    weight: float = 0.0           # how much, added up
    theirs: bool = False

    @property
    def left_alone(self) -> bool:
        return self.tried >= TRIES and (self.took + 1) / (self.tried + 2) < TOOK_TO


def survey(p: taste.Profile, taken_out: Iterable[dict] = (), brought: Iterable[dict] = ()) -> Dict[str, Kind]:
    """How the listener stands with every kind of music. `taken_out` are songs
    they took out of the playlist without hearing them: tried, and not liked.
    `brought` are the songs that were put in it: they count for the kind they
    were chosen for, whatever genres their album has in Plex."""
    chosen_for = {b['file']: b['kind'] for b in brought}
    kinds = {name: Kind(name) for name in WORDS}
    total = 0.0
    for key, song in p.by_key.items():
        kind = kinds.get(chosen_for.get(song.path) or kind_of(song.genres) or '')
        now = p.songs.get(key, 0.0)
        total += now if now >= taste.LIKED else 0.0
        if kind is None or key not in p.heard:
            continue
        kind.tried += 1
        kind.took += p.lasting.get(key, 0.0) >= taste.LIKED
        if now >= taste.LIKED:
            kind.likes += 1
            kind.weight += now
    for song in taken_out:
        if song.get('kind') in kinds:
            kinds[song['kind']].tried += 1
    for kind in kinds.values():
        kind.theirs = kind.likes >= KNOWN_SONGS or (
            kind.likes >= taste.GROUP_MIN_SONGS and kind.weight >= taste.GROUP_MIN_SHARE * total)
    return kinds


# -- which song -------------------------------------------------------------------------

def seeds_of(p: taste.Profile, open_kinds: Set[str], chance: random.Random) -> List[taste.Song]:
    """The songs they love to start from, a few per artist: those of the open
    kinds first, as they lead straight there, then the others in any order."""
    loved = [p.by_key[k] for k in sorted(p.heard) if k in p.by_key and p.lasting.get(k, 0.0) >= taste.LOVED]
    loved = [s for s in loved if _can_be_offered(s.title, s.genres)]
    chance.shuffle(loved)
    loved.sort(key=lambda s: kind_of(s.genres) not in open_kinds)
    seeds, of_artist = [], Counter()
    for song in loved:
        ak = taste.artist_key(song.artist)
        of_artist[ak] += 1
        if ak and of_artist[ak] <= SEEDS_PER_ARTIST:
            seeds.append(song)
    return seeds


class Lookups:
    """What was asked before, for any listener: the radios of songs, and the
    kinds of music artists turned out to be. At most RADIOS_A_NIGHT new radios
    are asked for (`ask`); `working` tells no answer from an empty one."""

    def __init__(self, ask: Callable[[str, str], List[dict]], working: Callable[[], bool] = lambda: True,
                 now: Optional[float] = None):
        self.ask, self.working, self.now = ask, working, time.time() if now is None else now
        self.left, self.lock = RADIOS_A_NIGHT, threading.Lock()
        with _state('explore_lookups') as state:
            self.radios, self.artists = ({k: v for k, v in (state[0].get(name) or {}).items() if self.now - v[0] < days * 86400}
                                         for name, days in (('radios', RADIO_DAYS), ('artists', ARTIST_DAYS)))

    def radio(self, artist: str, title: str) -> List[dict]:
        key = f'{artist}\n{title}'
        if key not in self.radios:
            with self.lock:
                if self.left <= 0:
                    return []
                self.left -= 1
            songs = [[s['artist'], s['title'], s.get('album') or ''] for s in self.ask(artist, title)]
            if not songs and not self.working():
                return []
            self.radios[key] = [self.now, songs]
        return [dict(zip(('artist', 'title', 'album'), song)) for song in self.radios[key][1]]

    def save(self) -> None:
        with _state('explore_lookups') as state:
            state[0] = {'radios': self.radios, 'artists': self.artists}


def _people(artist: str) -> Set[str]:
    """Who is behind an artist's name: "Ann & Bob" is Ann, Bob and the two together."""
    return {taste.artist_key(name) for name in (artist, *_JOINT.split(artist or ''))} - {''}


def votes_of(seeds: Iterable[taste.Song], radio: Callable[[str, str], List[dict]]) -> Dict[tuple, dict]:
    """{song_key: {'artist', 'title', 'album', 'like': the loved artists that
    lead to it}} of the songs in the radios of the seeds. An artist's own songs
    say nothing, and one they made with somebody else counts once for both."""
    seeds = list(seeds)
    with ThreadPoolExecutor(AT_ONCE) as pool:
        radios = list(pool.map(lambda s: radio(s.artist, s.title), seeds))
    votes: Dict[tuple, dict] = {}
    for seed, songs in zip(seeds, radios):
        for song in songs:
            if _people(song['artist']) & _people(seed.artist):
                continue
            album = song.get('album') if song.get('album') != 'Unknown' else ''
            entry = votes.setdefault(taste.song_key(song['artist'], song['title']),
                                     {'artist': song['artist'], 'title': song['title'], 'album': album or '', 'like': []})
            if not any(_people(seed.artist) & _people(other) for other in entry['like']):
                entry['like'].append(seed.artist)
    return votes


_turn = threading.Lock()


def _deezer(path: str, **params) -> dict:
    import requests
    for _try in range(4):
        with _turn:                                     # the lookups side by side keep to the limit together
            time.sleep(DEEZER_PAUSE)
        data = requests.get(f'https://api.deezer.com{path}', params=params, timeout=15).json()
        error = data.get('error') or {}
        if error.get('code') != TOO_FAST:
            return {} if error else data
        time.sleep(2)
    raise OSError('Deezer is asked too much')


class Deezer:
    """What Deezer's genres say of a song and of its artist."""

    def __init__(self, get: Callable[..., dict] = _deezer):
        self._get, self._albums = get, {}

    def _kinds_of_album(self, album_id) -> Set[str]:
        if album_id not in self._albums:
            genres = [g.get('name') or '' for g in (self._get(f'/album/{album_id}').get('genres') or {}).get('data') or []]
            never = any(_NEVER.search(g.casefold()) for g in genres)
            self._albums[album_id] = set() if never else {kind_of([g]) for g in genres} - {None}
        return self._albums[album_id]

    def song(self, artist: str, title: str) -> Tuple[Set[str], int, Optional[int]]:
        """(the kinds its album is listed as, how much it is played, its artist's id)."""
        from discography import plain_titles
        title = next(iter(plain_titles([title])), title)
        found = self._get('/search', q=f'artist:"{artist}" track:"{title}"', limit=3).get('data') or []
        track = next((t for t in found if taste.artist_key((t.get('artist') or {}).get('name')) == taste.artist_key(artist)), None)
        if track is None:
            return set(), 0, None
        return self._kinds_of_album(track['album']['id']), int(track.get('rank') or 0), track['artist'].get('id')

    def known_for(self, artist_id, kind: str) -> bool:
        """Whether at least half of the songs the artist is known for are of this kind."""
        songs = self._get(f'/artist/{artist_id}/top', limit=KNOWN_FOR).get('data') or []
        listed = [kind in self._kinds_of_album(t['album']['id']) for t in songs if t.get('album')]
        return bool(listed) and sum(listed) * 2 >= len(listed)


def ideas(p: taste.Profile, kinds: Dict[str, Kind], lookups: Lookups, deezer: Deezer,
          chance: random.Random, artists_out: Set[str] = frozenset(), songs_out: Set[tuple] = frozenset(),
          waiting: Iterable[dict] = ()) -> List[dict]:
    """The songs there is good reason to offer tonight, best first; often none.
    Each has its 'kind', the loved artists that lead to it ('like') and, when the
    library has it, its 'file'."""
    waiting = list(waiting)
    theirs = {k.name for k in kinds.values() if k.theirs}
    opened = {k.name for k in kinds.values() if not k.theirs and not k.left_alone}
    if not opened:
        return []
    artists_out = set(artists_out) | {taste.artist_key(w['artist']) for w in waiting}
    of_artist: Dict[str, Counter] = defaultdict(Counter)
    for song in p.by_key.values():
        of_artist[taste.artist_key(song.artist)][kind_of(song.genres)] += 1
    pool = []
    for key, song in votes_of(seeds_of(p, opened, chance), lookups.radio).items():
        ak = taste.artist_key(song['artist'])
        here = p.index.get(key, [])
        its_kind = of_artist[ak].most_common(1)[0][0] if ak in of_artist else None
        if (len(song['like']) < VOTES or key in songs_out or ak in artists_out or p.artists.get(ak, 0.0) < 0
                or (ak in p.disliked and ak not in p.passed_over) or any(k in p.heard for k in here)
                or its_kind in theirs or not _can_be_offered(song['title'])
                or (ak in lookups.artists and not opened & set(lookups.artists[ak][1]))):
            continue
        file = next((p.by_key[k].path for k in here if p.by_key[k].path), '')
        pool.append(dict(song, file=file))
    pool.sort(key=lambda s: -len(s['like']))
    in_there = Counter(w['kind'] for w in waiting)

    def check(song: dict) -> Optional[tuple]:
        try:
            listed, plays, artist_id = deezer.song(song['artist'], song['title'])
            lookups.artists[taste.artist_key(song['artist'])] = [lookups.now, sorted(listed)]
            kind = next((k for k in WORDS if k in listed & opened), None)
            if kind is None or listed & (theirs - {BROAD}) or not deezer.known_for(artist_id, kind):
                return None
        except Exception as exc:
            logger.debug(f"Deezer not asked about {song['artist']} - {song['title']}: {exc}")
            return None
        return in_there[kind], -len(song['like']), -plays, song['artist'], song['title'], dict(song, kind=kind)

    good: List[tuple] = []
    with ThreadPoolExecutor(AT_ONCE) as workers:
        for _votes, songs in groupby(pool[:CHECKED], key=lambda s: len(s['like'])):
            good += [found for found in workers.map(check, songs) if found]
            if len(good) >= IDEAS:                      # the songs left have fewer votes
                break
    return [song for *_order, song in sorted(good, key=lambda g: g[:5])][:IDEAS]


# -- the state --------------------------------------------------------------------------

def _state(name: str = 'explore'):
    import playlist_keeper
    return playlist_keeper._state(name, {})


def load() -> dict:
    with _state() as state:
        return state[0]


@dataclass
class _Inside:
    """What is in the playlist now, against what was put in it."""
    done: list = field(default_factory=list)                   # songs listened to: they leave
    waiting: Dict[str, dict] = field(default_factory=dict)     # file → {'kind', 'artist', 'title', 'at', ...}
    out: List[dict] = field(default_factory=list)              # songs taken out unheard


def look_inside(mine: dict, items: Iterable[object], p: taste.Profile, listened: Callable[[object], bool],
                now: float) -> _Inside:
    from playlist_keeper import KEEP_DAYS
    inside = _Inside(out=list(mine.get('out') or []))
    before = mine.get('waiting') or {}
    by_path = {s.path: s for s in p.by_key.values() if s.path}
    here = set()
    for item in items:
        path = taste.file_of(item)
        here.add(path)
        if listened(item):
            inside.done.append(item)
            continue
        song = p.by_key.get(str(item.ratingKey)) or taste.song_from_plex(item)
        noted = before.get(path) or {'kind': kind_of(song.genres) or '', 'artist': song.artist, 'title': song.title, 'at': now}
        inside.waiting[path] = dict(noted, seen=True)
    for path, noted in before.items():
        if path in here:
            continue
        song = by_path.get(path)
        if not noted.get('seen'):                       # downloaded, not in Plex yet
            if now - noted['at'] < KEEP_DAYS * 86400 and not (song and song.key in p.heard):
                inside.waiting[path] = noted
        elif song is not None and song.key not in p.heard:
            inside.out.append({k: noted.get(k) for k in ('kind', 'artist', 'title')})
    inside.out = inside.out[-OUT_KEPT:]
    return inside


# -- the daily pass -----------------------------------------------------------------------

def _names(names: List[str]) -> str:
    return ', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else ''.join(names)


def text_for(waiting: Iterable[dict]) -> str:
    """The playlist's description: what it is, and why each song is in it."""
    lines = [f"{w['artist']} – {w['title']} ({WORDS.get(w['kind'], 'something else')})"
             + (f": people who play {_names(w['like'][:3])} play it too" if w.get('like') else '') for w in waiting]
    return ("Music unlike what you usually play. A song only comes when several artists you love lead to it, so some "
            "weeks bring none. Each one stays here until you have listened to it.\n\n" + '\n'.join(lines)).strip()


def describe(playlist, waiting: Dict[str, dict]) -> None:
    """Write the playlist's description, for the songs in it."""
    import playlist_info
    playlist_info.describe(playlist, text_for(waiting[f] for f in map(taste.file_of, playlist.items()) if f in waiting))


def refresh(admin_server, server, section_name: str, user: str, is_admin: bool, now: Optional[float] = None,
            read: Optional[tuple] = None, lookups: Optional[Lookups] = None, deezer: Optional[Deezer] = None) -> int:
    """Take the songs one listener has heard out of their playlist (on their own
    account, `server`) and look for the next one. Returns how many songs wait."""
    import pinned_playlists
    now = time.time() if now is None else now
    name = playlist_name()
    _tracks, p = read or taste.read_listener(admin_server, server, section_name, user, is_admin, now=now)
    playlist = next((pl for pl in server.playlists() if pl.title.strip() == name and not getattr(pl, 'smart', False)
                     and getattr(pl, 'playlistType', 'audio') == 'audio'), None)
    items = list(playlist.items()) if playlist is not None else []
    mine = load().get(user) or {}
    inside = look_inside(mine, items, p, taste.listened_test(admin_server, user, is_admin), now)
    found: List[dict] = []
    if p.ready() and len(inside.waiting) < SIZE:
        if lookups is None:
            from similar_sources import SimilarSongs
            similar = SimilarSongs()
            lookups = Lookups(lambda artist, title: similar.song_radio(artist, title, sure=True),
                              lambda: not similar.youtube.failures, now)
        artists_out, songs_out = pinned_playlists.turned_down(user)
        artists_out |= {taste.artist_key(s['artist']) for s in inside.out}
        songs_out |= {taste.song_key(s['artist'], s['title']) for s in mine.get('brought') or []}
        found = ideas(p, survey(p, inside.out, mine.get('brought') or []), lookups, deezer or Deezer(),
                      random.Random(f'{user}{pinned_playlists._day(now)}'), artists_out, songs_out, inside.waiting.values())
        lookups.save()
    if playlist is not None and len(inside.done) == len(items):
        playlist.delete()
    elif playlist is not None:
        if inside.done:
            playlist.removeItems(inside.done)
        describe(playlist, inside.waiting)
    with _state() as state:
        state[0].setdefault(user, {}).update(waiting=inside.waiting, out=inside.out, next=found)
    logger.info(f"🌱 {user}: '{name}' holds {len(inside.waiting)} song(s), {len(inside.done)} listened to and taken out; next: "
                + (f"{found[0]['artist']} - {found[0]['title']} ({found[0]['kind']}, {len(found[0]['like'])} loved artists "
                   "lead to it)" if found else 'nothing sure enough today'))
    return len(inside.waiting)


# -- the song of the night ----------------------------------------------------------------------

def due(now: Optional[float] = None) -> List[str]:
    """The listeners who get a song now: once a day at most, from the hour
    pinned playlists get theirs."""
    import pinned_playlists
    now = time.time() if now is None else now
    if not enabled() or time.localtime(now).tm_hour < pinned_playlists.PLAYLIST_HOUR:
        return []
    return [user for user, mine in load().items() if mine.get('next') and mine.get('day') != pinned_playlists._day(now)]


def settled(user: str, song: Optional[dict] = None, file: str = '', now: Optional[float] = None) -> None:
    """Tonight's turn is over. The song goes at the end of the playlist, which is
    made for the first one, once Plex knows its file."""
    import pinned_playlists
    import playlist_keeper
    now = time.time() if now is None else now
    after = None
    with _state() as state:
        mine = state[0].setdefault(user, {})
        mine['day'], mine['next'] = pinned_playlists._day(now), []
        if song:
            waiting = mine.setdefault('waiting', {})
            after = next((path for path, w in reversed(list(waiting.items())) if w.get('seen')), None)
            noted = {k: song[k] for k in ('kind', 'artist', 'title', 'like')}
            waiting[os.path.normpath(file)] = dict(noted, at=now)
            mine.setdefault('brought', []).append(dict(noted, at=now, file=os.path.normpath(file)))
    if song:
        playlist_keeper._add_places([playlist_keeper._entry(user, playlist_name(), file, after, 0, create=True)])
