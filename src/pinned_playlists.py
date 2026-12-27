"""A playlist pinned in Plexamp grows by one new song a night, and keeps its songs.

Once a day, from PLAYLIST_HOUR on (a newly pinned playlist at once), MusicAI
picks one song the library doesn't have that sounds like the playlist: SEEDS
songs of it, by different artists and other ones every day, are looked up in
YouTube Music's song radio and Deezer's artist radio (similar_sources), and the
song most of them lead to wins (`ideas`). Left out are songs the listener
turned down (blacklisted), artists they rate low or keep skipping, the last
artists added, and other versions (live, sped up...) of a song.

**Where it goes** (`home_of`):

- a playlist MusicAI made (an AI playlist, a copy of a linked one, "You Might
  Like"...): into the playlist itself;
- a playlist the listener made, or a smart one, which can't be added to: into
  a playlist of its own, "More like <name>", so theirs is never changed;
- the playlists that make MusicAI do something (Delete, Fix Metadata, Manual
  Fix, Soon to go, Are You Sure?) are left alone, and so is "Explore Different
  Taste", which only takes songs unlike what the listener plays (explore.py).

The song is on probation like every pick of MusicAI's, and the metadata daemon
puts it in the playlist once Plex has scanned it (playlist_keeper). A song the
listener takes out again never comes back, and nothing more by its artist is
added to that playlist.

**What is kept.** While a playlist is pinned the library review deletes none
of its songs (`kept`, read by pins.kept_by). Smart playlists and those MusicAI
fills and empties are no choice of songs, so they keep nothing.

The state is part of the pin, in DATA_DIR/pins.json (pins.py).
"""
import logging
import os
import random
import sqlite3
import time
from collections import Counter
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Set, Tuple

import pins

logger = logging.getLogger('musicai.pins')

PREFIX = os.environ.get('MORE_LIKE_PREFIX', 'More like ')
PLAYLIST_HOUR = min(23, pins._env_int('PINNED_PLAYLIST_HOUR', 3))
SEEDS = 8
IDEAS = 3                       # songs tried in one night until one downloads
LOOK_HOURS = 6                  # how often a pinned playlist's songs are noted
LAST_ARTISTS = 3
DISLIKED_RATING, LIKED_RATING = 2, 6            # Plex ratings: 1★ and 3★


# -- which playlist it is -------------------------------------------------------------

def _filled_by_musicai() -> Set[str]:
    """Playlists whose songs come and go by themselves."""
    import taste
    return taste.automatic_playlists()


def home_of(title: str, smart: bool, summary: str = '') -> Tuple[Optional[str], bool]:
    """(the playlist new songs go in, whether it is one of its own); (None,
    False) for a playlist that is left alone."""
    import ai_playlist
    import explore
    import playlist_info
    import playlist_keeper
    if title in playlist_keeper.kept_by_musicai() | {explore.playlist_name()}:
        return None, False
    made_here = (title in _filled_by_musicai() or title.startswith((ai_playlist.PREFIX, PREFIX))
                 or (summary or '').startswith(playlist_info.MARK))
    return (title, False) if made_here and not smart else (PREFIX + title, True)


def _find(server, key: str):
    return next((p for p in server.playlists() if str(p.ratingKey) == str(key)), None)


def _each_playlist() -> List[Tuple[str, str, dict]]:
    return [(user, pin_id, pin) for user, me in pins.load().items() for pin_id, pin in me['pins'].items()
            if pin['type'] == 'playlist']


def _edit(user: str, pin_id: str, **changes) -> None:
    with pins.editing() as data:
        pin = data.get(user, {}).get('pins', {}).get(pin_id)
        if pin is not None:
            pin.update(changes)


def look(server_for, now: Optional[float] = None) -> None:
    """Note what each pinned playlist holds and where its new songs go.
    `server_for(user)` is that listener's own Plex connection."""
    now = now or time.time()
    for user, pin_id, pin in _each_playlist():
        if 'looked' in pin and now - pin['looked'] < LOOK_HOURS * 3600:
            continue
        try:
            server = server_for(user)
            playlist = _find(server, pin['key']) if server is not None else None
            if playlist is None:
                continue
            smart = bool(getattr(playlist, 'smart', False))
            home, separate = home_of(playlist.title, smart, getattr(playlist, 'summary', '') or '')
            chosen = not smart and home is not None and playlist.title not in _filled_by_musicai()
            kept = [str(t.ratingKey) for t in playlist.items()] if chosen else []
        except Exception as exc:
            logger.warning(f"📌 A pinned playlist was not read: {type(exc).__name__}")
            continue
        _edit(user, pin_id, title=playlist.title, home=home, separate=separate, kept=kept, looked=now,
              note='' if home else 'left alone: MusicAI works with this one')


# -- the song of the day ----------------------------------------------------------------

def _day(now: float) -> str:
    return datetime.fromtimestamp(now).strftime('%Y-%m-%d')


def due(now: Optional[float] = None) -> List[Tuple[str, str]]:
    """(user, pin id) of the playlists that get a song now: once a day, from
    PLAYLIST_HOUR on; one that never got any, at once. A "More like" playlist
    pinned next to the one it belongs to grows through that one."""
    now = now or time.time()
    everything = _each_playlist()
    fed = {(user, pin.get('home')) for user, _id, pin in everything if pin.get('separate')}
    out = []
    for user, pin_id, pin in everything:
        if not pin.get('home') or (not pin.get('separate') and (user, pin['home']) in fed):
            continue
        if pin.get('day') == _day(now) or (pin.get('day') and datetime.fromtimestamp(now).hour < PLAYLIST_HOUR):
            continue
        out.append((user, pin_id))
    return out


def turned_down(user: str) -> Tuple[Set[str], Set[tuple]]:
    """(artists, songs) the listener doesn't want: artists with a song rated
    1★ and none 3★ or more, or whose songs they mostly dislike; blacklisted songs."""
    import library_review
    import taste
    path = next((p for name, p in library_review.user_databases().items() if name.casefold() == user.casefold()), None)
    if path is None:
        return set(), set()
    low, good, likings = set(), set(), {}
    conn = sqlite3.connect(path)
    try:
        for artist, rating, liking, heard in conn.execute('SELECT artist, rating, liking, heard FROM track_scores'):
            key = taste.artist_key(artist)
            if 0 < (rating or 0) <= DISLIKED_RATING:
                low.add(key)
            elif (rating or 0) >= LIKED_RATING:
                good.add(key)
            if heard:
                likings.setdefault(key, []).append(liking or 0.0)
        songs = {taste.song_key(a, t) for a, t in conn.execute('SELECT artist, title FROM blacklist')}
    finally:
        conn.close()
    skipped = {k for k, values in likings.items() if len(values) >= 2 and sum(values) / len(values) < 0}
    return ((low | skipped) - good), songs


def seeds_of(tracks: Iterable, chance: random.Random) -> List[Tuple[str, str]]:
    """(artist, title) of SEEDS songs by different artists, without the ones
    the listener rated low."""
    import taste
    tracks = [t for t in tracks if not 0 < (getattr(t, 'userRating', 0) or 0) <= 2 * DISLIKED_RATING]
    chance.shuffle(tracks)
    names = lambda t: ((getattr(t, 'originalTitle', '') or getattr(t, 'grandparentTitle', '') or '').strip(), t.title)
    first, others, seen = [], [], set()
    for artist, title in map(names, tracks):
        if artist and title:
            (others if taste.artist_key(artist) in seen else first).append((artist, title))
            seen.add(taste.artist_key(artist))
    return (first + others)[:SEEDS]


def owned_songs(section) -> Set[tuple]:
    """The songs the library has, by performing and by album artist."""
    import taste
    return {taste.song_key(artist, track.title) for track in section.searchTracks()
            for artist in (getattr(track, 'originalTitle', ''), getattr(track, 'grandparentTitle', '')) if artist}


def ideas(seeds: Iterable[Tuple[str, str]], lookup, owned: Set[tuple], artists_out: Set[str],
          songs_out: Set[tuple], limit: int = IDEAS) -> List[dict]:
    """The new songs the seeds lead to, the one most of them lead to first,
    one per artist."""
    import taste
    from discography import is_other_version
    votes: Dict[tuple, dict] = {}
    for artist, title in seeds:
        place = Counter()
        for found in lookup.song_radio(artist, title) + lookup.artist_radio(artist):
            key = taste.song_key(found.get('artist'), found.get('title'))
            place[found.get('source')] += 1
            if (not found.get('artist') or not found.get('title') or key in owned or key in songs_out
                    or taste.artist_key(found['artist']) in artists_out or is_other_version(found['title'])):
                continue
            entry = votes.setdefault(key, {'song': found, 'seeds': set(), 'strength': 0.0})
            entry['seeds'].add((artist, title))
            entry['strength'] += float(found.get('weight') or 1.0) / (1 + 0.1 * (place[found.get('source')] - 1))
    out, seen = [], set()
    for entry in sorted(votes.values(), key=lambda e: (-len(e['seeds']), -e['strength'])):
        song, artist = entry['song'], taste.artist_key(entry['song']['artist'])
        if artist not in seen:
            seen.add(artist)
            album = song.get('album') if song.get('album') != 'Unknown' else ''
            out.append({'artist': song['artist'], 'title': song['title'], 'album': album or '',
                        'like': next(iter(sorted(entry['seeds']))), 'seeds': len(entry['seeds'])})
        if len(out) >= limit:
            break
    return out


def plan(user: str, pin_id: str, server, section, lookup=None, now: Optional[float] = None) -> Optional[dict]:
    """What to add today: {'home', 'separate', 'after', 'songs'}, `after` being
    the file of the playlist's last song. None when the playlist can't be read."""
    import playlist_keeper
    import taste
    now = now or time.time()
    pin = pins.load().get(user, {}).get('pins', {}).get(pin_id)
    playlist = _find(server, pin['key']) if pin else None
    if playlist is None:
        return None
    items = list(playlist.items())
    home = items if not pin.get('separate') else []
    if pin.get('separate'):
        other = next((p for p in server.playlists() if p.title == pin['home'] and not getattr(p, 'smart', False)), None)
        home = list(other.items()) if other is not None else []
    here = {f for t in home for f in playlist_keeper._files(t)}
    grown = pin.get('grown', [])
    for song in grown:
        if song['file'] in here:
            song['seen'] = True
        elif song.get('seen') and pin['home'] not in _filled_by_musicai():
            song['out'] = True                              # the listener took it out
    _edit(user, pin_id, grown=grown)
    artists_out, songs_out = turned_down(user)
    artists_out |= {taste.artist_key(s['artist']) for s in grown if s.get('out')}
    artists_out |= {taste.artist_key(s['artist']) for s in grown[-LAST_ARTISTS:]}
    songs_out |= {taste.song_key(s['artist'], s['title']) for s in grown}
    owned = owned_songs(section)
    if lookup is None:
        from similar_sources import SimilarSongs
        lookup = SimilarSongs()
    songs = ideas(seeds_of(items, random.Random(f'{pin_id}{_day(now)}')), lookup, owned, artists_out, songs_out)
    last = playlist_keeper._files(home[-1]) if home else []
    return {'home': pin['home'], 'separate': pin.get('separate', False), 'after': last[0] if last else None, 'songs': songs}


def settled(user: str, pin_id: str, song: Optional[dict] = None, file: str = '', now: Optional[float] = None) -> None:
    """Today's turn is over: with the song that was added, or without any."""
    now = now or time.time()
    with pins.editing() as data:
        pin = data.get(user, {}).get('pins', {}).get(pin_id)
        if pin is None:
            return
        pin['day'] = _day(now)
        if song:
            pin.setdefault('grown', []).append({'artist': song['artist'], 'title': song['title'],
                                                'file': os.path.normpath(file), 'at': now})


def put(user: str, today: dict, file: str) -> None:
    """The song goes at the end of its playlist once Plex knows the file; a
    "More like" playlist is made with its first song."""
    import playlist_keeper
    entry = playlist_keeper._entry(user, today['home'], file, today['after'], 0, create=today['separate'])
    playlist_keeper._add_places([entry])


def added_files(user: str) -> Set[str]:
    """Files of the songs MusicAI added to the listener's pinned playlists:
    being in there is not their choice."""
    return {s['file'] for name, _id, pin in _each_playlist() if name.casefold() == (user or '').casefold()
            for s in pin.get('grown', [])}


def text_for(title: str) -> Optional[str]:
    """The description of a "More like" playlist."""
    if not title.startswith(PREFIX) or len(title) <= len(PREFIX):
        return None
    return (f'New songs that sound like "{title[len(PREFIX):]}": one a night while that playlist is pinned in Plexamp. '
            "Take a song out and nothing more by its artist comes in.")
