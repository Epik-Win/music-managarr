""""Explore Different Taste": songs from kinds of music a listener has hardly
tried, chosen for how likely they are to like them.

Every other pick follows what a listener already loves, so a kind of music
they never gave a chance stays away for good. This playlist gives it one.

**Which kinds** (`survey`). Every song belongs to one kind of music (KINDS), by
the genres Plex lists for its album, else its artist. For each kind MusicAI
counts the songs the listener tried and the ones they took to (taste.liking):

- a kind they like many songs of is theirs already (KNOWN_SONGS, or enough for
  a taste group): their other playlists serve it;
- a kind they tried TRIES songs of without taking to it is left alone;
- the others are open. Those they took to so far come first, with a bonus for
  how little they were tried, so a kind they never heard gets its turn.

**Which songs** (`candidates`). Two rankings are added up, as neither is enough
alone: how much a song sounds like the ones they love (Plex's sonic analysis,
looking further than Picked for You does) or is by an artist they like, and
how well known it is (Plex's listener count). A song that is half of a kind
they already like (country pop for a pop listener) comes a little later than
one that is wholly of the new kind. Left out are artists they turned down, holiday, religious, children's and spoken recordings, and live or remixed
versions.

**How it fills.** SIZE places, KINDS_AT_ONCE kinds at a time, one song per
artist. Songs come from the library first; one place a night goes to a song the
library doesn't have (`ideas`), which the songs they took to in that kind lead
to. A song stays until they have listened to it, so nothing is downloaded for a
playlist nobody plays. Each song heard through, skipped or taken out counts
for or against its kind the next day.

The metadata daemon tops the playlist up once a day (`refresh`) and leaves the
kind and seeds of the next new song in DATA_DIR/explore.json; the Discord bot,
which has the downloader, gets it at night (`due`, `ideas`, `settled`).
"""
from __future__ import annotations

import logging
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import taste

logger = logging.getLogger('musicai.explore')

SIZE = max(3, int(taste._env_float('EXPLORE_SIZE', 12)))
KINDS_AT_ONCE = 4
PER_KIND = 3                      # songs of one kind waiting at once
KNOWN_SONGS = 20                  # songs of a kind they like now that make it theirs, whatever else they like
TRIES = 8                         # songs tried before a kind can be left alone
TOOK_TO = 0.3                     # ... when fewer than about this share of them were liked
UNTRIED_BONUS = 0.5
NEW_SONG_PROMISE = 0.4            # a new song is only downloaded for a kind that looks this good
SOUND_DISTANCE, SOUND_SONGS = 0.6, 500        # how far from a loved song a song of another kind may sound
FAMILIAR_KIND = 1.0               # how far back a song's genres of kinds they already like put it, by their share
WORTH_OFFERING = 1.2              # both rankings run from 0 (best) to 1: a song further back is left out
SEEDS, MIN_SEEDS = 8, 6
IDEAS_CHECKED = 20
OUT_KEPT = 200

# (kind, how its description names it, words a genre starts a word with,
# Deezer's genre). A genre is read part by part ("Rap/Hip Hop"), each part
# tried against the kinds in this order. Only kinds Plex's genres tell apart
# are here: metal is "Pop/Rock" to Plex, so nobody can be said not to have
# tried it.
KINDS = (
    ('Jazz', 'jazz', ('jazz', 'swing', 'bebop'), 129),
    ('Blues', 'blues', ('blues',), 153),
    ('Country', 'country', ('country', 'bluegrass', 'americana'), 84),
    ('Folk', 'folk', ('folk',), 466),
    ('Latin', 'Latin', ('latin', 'reggaeton', 'salsa', 'cumbia', 'bossa', 'samba', 'tango', 'bachata'), 197),
    ('Reggae', 'reggae', ('reggae', 'dancehall', 'ska'), 144),
    ('World', 'world music', ('international', 'world', 'african', 'afro', 'asian', 'k-pop', 'j-pop', 'indian',
                              'arab', 'celtic', 'brazil', 'chanson'), 2),
    ('Vocal', 'vocal classics', ('vocal', 'easy listening', 'lounge'), None),
    ('Soul & R&B', 'soul and R&B', ('r&b', 'rnb', 'soul', 'funk', 'disco', 'motown'), 169),
    ('Soundtracks', 'soundtracks', ('film', 'game', 'score', 'soundtrack', 'stage', 'musical'), 173),
    ('Classical', 'classical', ('classical', 'opera', 'orchestral', 'new age', 'avant-garde', 'baroque'), 98),
    ('Electronic', 'electronic', ('electro', 'dance', 'house', 'techno', 'trance', 'edm', 'dubstep', 'drum',
                                  'ambient'), 106),
    ('Rap', 'rap', ('rap', 'hip hop', 'hip-hop', 'hiphop', 'trap', 'grime', 'drill'), 116),
    ('Pop & rock', 'pop and rock', ('pop', 'rock', 'alternative', 'metal', 'punk', 'grunge', 'indie'), 152),
)
WORDS = {name: words for name, words, _g, _d in KINDS}
DEEZER_GENRE = {name: genre for name, _w, _g, genre in KINDS}
_READ = [(name, re.compile(r'\b(?:' + '|'.join(map(re.escape, starts)) + ')')) for name, _w, starts, _d in KINDS]
_NEVER = re.compile(r'\b(?:holiday|christmas|religious|gospel|christian|worship|child|kids|comedy|spoken|audiobook)')
_SEASONAL = re.compile(r"\b(?:christmas|x-?mas|santa|no[eë]l|navidad|jingle|mistletoe|reindeer|sleigh|snowman|"
                       r"let it snow|most wonderful time|winter wonderland|silent night|holy night)\b", re.IGNORECASE)


def enabled() -> bool:
    return os.environ.get('ENABLE_EXPLORE_PLAYLIST', 'true').strip().lower() not in ('0', 'false', 'no', 'off')


def downloads_enabled() -> bool:
    return enabled() and os.environ.get('EXPLORE_NEW_SONGS', 'true').strip().lower() not in ('0', 'false', 'no', 'off')


def playlist_name() -> str:
    return os.environ.get('EXPLORE_PLAYLIST_NAME', '').strip() or 'Explore Different Taste'


# -- kinds of music ------------------------------------------------------------------

def kind_of(genres: Iterable[str]) -> Optional[str]:
    """The kind of music of a song with these genres, the first that names one."""
    for genre in genres or ():
        for part in re.split(r'[/,;|]', str(genre or '').casefold()):
            for name, words in _READ:
                if words.search(part):
                    return name
    return None


def _can_be_offered(song: taste.Song) -> bool:
    from discography import is_other_version
    return not (any(_NEVER.search(str(g).casefold()) for g in song.genres) or _SEASONAL.search(song.title)
                or is_other_version(song.title))


@dataclass
class Kind:
    name: str
    tried: int = 0                # songs of it they heard, skipped, rated or took out of the playlist
    took: int = 0                 # ... they took to
    likes: int = 0                # songs of it they like now
    weight: float = 0.0           # how much, added up
    theirs: bool = False

    @property
    def promise(self) -> float:
        """The share of its songs they took to, 0.5 with nothing tried."""
        return (self.took + 1) / (self.tried + 2)

    @property
    def left_alone(self) -> bool:
        return self.tried >= TRIES and self.promise < TOOK_TO

    @property
    def turn(self) -> float:
        return self.promise + UNTRIED_BONUS / (self.tried + 1) ** 0.5


def survey(p: taste.Profile, taken_out: Iterable[dict] = (), brought: Iterable[dict] = ()) -> Dict[str, Kind]:
    """How the listener stands with every kind of music. `taken_out` are songs
    they took out of the playlist without hearing them: tried, and not liked.
    `brought` are the songs downloaded for it: they count for the kind they
    were chosen for, whatever genres their album has."""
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


def open_kinds(kinds: Dict[str, Kind]) -> List[Kind]:
    """The kinds worth exploring, the next one to try first."""
    return sorted((k for k in kinds.values() if not k.theirs and not k.left_alone), key=lambda k: -k.turn)


# -- which songs ------------------------------------------------------------------------

def sounds_like_loved(p: taste.Profile, neighbours: Callable[[str], List[Tuple[str, float]]]) -> Dict[str, float]:
    """{Plex key: how much it sounds like the loved songs}."""
    score: Dict[str, float] = defaultdict(float)
    for seed in p.seeds:
        weight = max(0.0, p.songs.get(seed.key, 0.0))
        for key, distance in neighbours(seed.key):
            score[key] += weight * max(0.0, 1 - distance / SOUND_DISTANCE)
    return score


def _ranks(values: Dict[str, float]) -> Dict[str, float]:
    """{key: 0 (highest) … 1}, equal values sharing a rank."""
    order = sorted(values.values(), reverse=True)
    first: Dict[float, int] = {}
    for i, value in enumerate(order):
        first.setdefault(value, i)
    return {key: first[value] / max(len(order), 1) for key, value in values.items()}


def candidates(p: taste.Profile, sound: Dict[str, float], known: Dict[str, int], artists_out: Set[str] = frozenset(),
               skip: Set[str] = frozenset(), theirs: Set[str] = frozenset()) -> Dict[str, List[str]]:
    """{kind: Plex keys of library songs of it they never heard, best first}.
    `known` is how many listeners a song has; `skip` are keys to leave out,
    `theirs` the kinds of music that are the listener's already."""
    by_kind: Dict[str, List[taste.Song]] = defaultdict(list)
    for key, song in p.by_key.items():
        ak = taste.artist_key(song.artist)
        if (key in p.heard or key in skip or not ak or ak in artists_out or p.artists.get(ak, 0.0) < 0
                or (ak in p.disliked and ak not in p.passed_over)):
            continue
        kind = kind_of(song.genres)
        if kind and _can_be_offered(song):
            by_kind[kind].append(song)
    out = {}
    for kind, songs in by_kind.items():
        personal = _ranks({s.key: round(sound.get(s.key, 0.0) + max(0.0, p.artists.get(taste.artist_key(s.artist), 0.0)), 4)
                           for s in songs})
        popular = _ranks({s.key: known.get(s.key, 0) for s in songs})
        place = {s.key: personal[s.key] + popular[s.key]
                 + FAMILIAR_KIND * sum(kind_of([g]) in theirs for g in s.genres) / len(s.genres) for s in songs}
        out[kind] = [s.key for s in sorted(songs, key=lambda s: (place[s.key], popular[s.key], s.key))
                     if place[s.key] <= WORTH_OFFERING]
    return out


def fill(order: Sequence[Kind], found: Dict[str, List[str]], p: taste.Profile, places: int,
         waiting: Iterable[Tuple[str, str]] = ()) -> List[Tuple[str, str]]:
    """[(kind, Plex key)] for the free places: KINDS_AT_ONCE kinds take turns,
    the one with the fewest songs waiting first; when they run out of songs the
    next kinds step in. `waiting` are the (kind, artist) already in there."""
    waiting = list(waiting)
    here = Counter(kind for kind, _a in waiting)
    artists = {taste.artist_key(a) for _k, a in waiting}
    queues = {k.name: list(found.get(k.name, ())) for k in order}
    line = [k.name for k in order if queues[k.name]]
    active, line = line[:KINDS_AT_ONCE], line[KINDS_AT_ONCE:]
    picked: List[Tuple[str, str]] = []
    while active and len(picked) < places:
        kind = min(active, key=lambda k: here[k])
        key = None
        while queues[kind] and here[kind] < PER_KIND and key is None:
            song = p.by_key[queues[kind].pop(0)]
            if taste.artist_key(song.artist) not in artists:
                key = song.key
                artists.add(taste.artist_key(song.artist))
        if key is None:
            active.remove(kind)
            if line:
                active.append(line.pop(0))
            continue
        here[kind] += 1
        picked.append((kind, key))
    return picked


# -- the state --------------------------------------------------------------------------

def _state():
    import playlist_keeper
    return playlist_keeper._state('explore', {})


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

def text_for(kinds: Iterable[str]) -> str:
    names = [WORDS[k] for k in dict.fromkeys(kinds) if k in WORDS]
    listed = ', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else ''.join(names)
    return ("Kinds of music you've hardly tried" + (f", now {listed}" if listed else '')
            + ": the songs closest to what you love, and the best known. Each one stays here until you have listened "
              "to it. Hear one through and more like it come; skip it or take it out and another kind gets its turn.")


def _seeds(p: taste.Profile, kind: str, found: Sequence[str]) -> List[List[str]]:
    """Songs to start from for a new one of this kind: those they took to, then
    the best of the library's, each by another artist."""
    took = sorted((k for k in p.heard if k in p.by_key and p.lasting.get(k, 0.0) >= taste.LIKED
                   and kind_of(p.by_key[k].genres) == kind and _can_be_offered(p.by_key[k])), key=lambda k: (-p.lasting[k], k))
    seeds, artists = [], set()
    for key in took + list(found):
        song = p.by_key[key]
        ak = taste.artist_key(song.artist)
        if ak and ak not in artists:
            artists.add(ak)
            seeds.append([song.artist, song.title])
        if len(seeds) >= SEEDS:
            break
    return seeds


def next_new(order: Sequence[Kind], found: Dict[str, List[str]], p: taste.Profile, last: Dict[str, float]) -> Optional[dict]:
    """{'kind', 'seeds'} of the next song to download: the kind that has waited
    longest for one, those the library has least of first. Only kinds Deezer has
    a genre for, as that is how a song is known to be of the kind."""
    good = [k for k in order if k.promise >= NEW_SONG_PROMISE and DEEZER_GENRE[k.name]]
    if not good:
        return None
    kind = min(good, key=lambda k: (last.get(k.name, 0.0), len(found.get(k.name, ())))).name
    return {'kind': kind, 'seeds': _seeds(p, kind, found.get(kind, ()))}


def refresh(admin_server, server, section_name: str, user: str, is_admin: bool, now: Optional[float] = None,
            read: Optional[tuple] = None) -> int:
    """Top up one listener's playlist on their own account (`server`). Songs
    they listened to leave, the others stay. A listener whose taste isn't known
    yet gets nothing new. Returns the number of songs in it."""
    import pinned_playlists
    import playlist_info
    now = time.time() if now is None else now
    name = playlist_name()
    tracks, p = read or taste.read_listener(admin_server, server, section_name, user, is_admin, now=now)
    lists = [pl for pl in server.playlists() if getattr(pl, 'playlistType', 'audio') == 'audio'
             and not getattr(pl, 'smart', False)]
    playlist = next((pl for pl in lists if pl.title.strip() == name), None)
    items = list(playlist.items()) if playlist is not None else []
    mine = load().get(user) or {}
    inside = look_inside(mine, items, p, taste.listened_test(admin_server, user, is_admin), now)

    picks: List[Tuple[str, str]] = []
    following = None
    free = SIZE - len(inside.waiting)
    if p.ready() and free > 0:
        artists_out = pinned_playlists.turned_down(user)[0] | {taste.artist_key(s['artist']) for s in inside.out}
        elsewhere = {str(i.ratingKey) for pl in lists if pl is not playlist and pl.title in taste.automatic_playlists()
                     for i in pl.items()}
        kinds = survey(p, inside.out, mine.get('brought') or [])
        order = open_kinds(kinds)
        near = taste.song_neighbours(admin_server, SOUND_SONGS, SOUND_DISTANCE)
        known = {key: int(getattr(t, 'ratingCount', 0) or 0) for key, t in tracks.items()}
        here = elsewhere | {s.key for s in p.by_key.values() if s.path in inside.waiting}
        found = candidates(p, sounds_like_loved(p, near) if order else {}, known, artists_out, here,
                           {k.name for k in kinds.values() if k.theirs})
        if downloads_enabled():
            following = next_new(order, found, p, mine.get('last_new') or {})
        picks = fill(order, found, p, free - bool(following), [(w['kind'], w['artist']) for w in inside.waiting.values()])
    for kind, key in picks:
        song = p.by_key[key]
        inside.waiting[song.path or key] = {'kind': kind, 'artist': song.artist, 'title': song.title, 'at': now, 'seen': True}

    chosen = [tracks[key] for _k, key in picks]
    if chosen and playlist is None:
        playlist = server.createPlaylist(name, items=chosen)
    elif chosen:
        playlist.addItems(chosen)
    if playlist is not None and inside.done:
        playlist.removeItems(inside.done)
    if playlist is not None and len(items) + len(chosen) == len(inside.done):
        playlist.delete()
        playlist = None
    with _state() as state:
        state[0].setdefault(user, {}).update(waiting=inside.waiting, out=inside.out, next=following)
    counts = Counter(w['kind'] for w in inside.waiting.values())
    if playlist is not None:
        playlist_info.describe(playlist, text_for(k for k, _n in counts.most_common()))
    logger.info(f"🌱 {user}: '{name}' holds {len(inside.waiting)} song(s) ("
                + (', '.join(f"{k or 'other'} {n}" for k, n in counts.most_common()) or 'none')
                + f"): {len(picks)} new, {len(inside.done)} listened to and taken out"
                + (f"; next new song: {following['kind']}" if following else ''))
    return len(inside.waiting)


# -- the new song of the night --------------------------------------------------------------

def due(now: Optional[float] = None) -> List[str]:
    """The listeners who get a new song now: once a day, from the hour pinned
    playlists get theirs."""
    import pinned_playlists
    now = time.time() if now is None else now
    if not downloads_enabled() or time.localtime(now).tm_hour < pinned_playlists.PLAYLIST_HOUR:
        return []
    return [user for user, mine in load().items() if mine.get('next') and mine.get('day') != pinned_playlists._day(now)]


def _deezer(path: str, **params) -> dict:
    import requests
    data = requests.get(f'https://api.deezer.com{path}', params=params, timeout=15).json()
    return data if isinstance(data, dict) and not data.get('error') else {}


def well_known(kind: str, get: Callable[..., dict] = _deezer) -> List[Tuple[str, str]]:
    """(artist, title) of the songs Deezer's listeners play most of this kind,
    for a kind the library has next to nothing of."""
    genre = DEEZER_GENRE.get(kind)
    if not genre:
        return []
    try:
        songs = get(f'/chart/{genre}/tracks', limit=50).get('data') or []
    except Exception as exc:
        logger.debug(f"Deezer's {kind} chart not read: {exc}")
        return []
    return [(s['artist']['name'], s['title']) for s in songs
            if (s.get('artist') or {}).get('name') and s.get('title') and not _SEASONAL.search(s['title'])]


def on_deezer(artist: str, title: str, get: Callable[..., dict] = _deezer) -> Tuple[Set[Optional[str]], int]:
    """(the kinds of music of a song by the genres of its Deezer album, how much
    Deezer's listeners play it); none when Deezer doesn't say. A blues album is
    listed there as "Rock" and "Blues", hence all of them."""
    try:
        song = next(iter(get('/search', q=f'artist:"{artist}" track:"{title}"', limit=1).get('data') or []), None)
        album = get(f"/album/{song['album']['id']}") if song else {}
        genres = (album.get('genres') or {}).get('data') or []
        return {kind_of([g.get('name')]) for g in genres}, int((song or {}).get('rank') or 0)
    except Exception as exc:
        logger.debug(f"Genres of {artist} - {title} not read: {exc}")
        return set(), 0


def ideas(user: str, section, lookup=None, get: Callable[..., dict] = _deezer) -> List[dict]:
    """New songs to try tonight, best first: the ones most of the seeds lead to,
    the best known first among equals (one seed alone says little). A radio drifts to other music, so only
    songs Deezer lists as the kind being explored are taken. For a kind the
    library has few songs of, the best known songs of it are seeds too, and
    ideas themselves."""
    import pinned_playlists
    mine = load().get(user) or {}
    wanted = mine.get('next')
    if not wanted:
        return []
    kind, seeds = wanted['kind'], [tuple(s) for s in wanted['seeds']]
    chart = well_known(kind, get) if len(seeds) < MIN_SEEDS else []
    seeds = list(dict.fromkeys(seeds + chart))[:SEEDS]
    artists_out, songs_out = pinned_playlists.turned_down(user)
    artists_out |= {taste.artist_key(s['artist']) for s in (mine.get('out') or []) + list((mine.get('waiting') or {}).values())}
    songs_out |= {taste.song_key(s['artist'], s['title']) for s in mine.get('brought') or []}
    if lookup is None:
        from similar_sources import SimilarSongs
        lookup = SimilarSongs()
    owned = pinned_playlists.owned_songs(section)
    found = pinned_playlists.ideas(seeds, lookup, owned, artists_out, songs_out, IDEAS_CHECKED)
    unwanted = owned | songs_out | {taste.song_key(s['artist'], s['title']) for s in found}
    found += [{'artist': a, 'title': t, 'album': '', 'like': (a, t), 'seeds': 0} for a, t in chart
              if taste.song_key(a, t) not in unwanted and taste.artist_key(a) not in artists_out][:IDEAS_CHECKED]
    good = []
    for song in found:
        its_kinds, plays = on_deezer(song['artist'], song['title'], get)
        if kind in its_kinds and not _SEASONAL.search(song['title']):
            good.append((-max(1, song['seeds']), -plays, len(good), dict(song, kind=kind)))
    return [song for *_order, song in sorted(good)][:pinned_playlists.IDEAS]


def settled(user: str, kind: str, song: Optional[dict] = None, file: str = '', now: Optional[float] = None) -> None:
    """Tonight's turn is over. A song that was downloaded goes at the end of the
    playlist once Plex knows its file."""
    import pinned_playlists
    import playlist_keeper
    now = time.time() if now is None else now
    after = None
    with _state() as state:
        mine = state[0].setdefault(user, {})
        mine['day'], mine['next'] = pinned_playlists._day(now), None
        mine.setdefault('last_new', {})[kind] = now
        if song:
            waiting = mine.setdefault('waiting', {})
            after = next((path for path, w in reversed(list(waiting.items())) if w.get('seen')), None)
            noted = {'kind': kind, 'artist': song['artist'], 'title': song['title'], 'at': now}
            waiting[os.path.normpath(file)] = noted
            mine.setdefault('brought', []).append(dict(noted, file=os.path.normpath(file)))
    if song:
        playlist_keeper._add_places([playlist_keeper._entry(user, playlist_name(), file, after, 0, create=True)])
