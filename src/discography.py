"""What an artist or an album holds, from Deezer and MusicBrainz.

**Who the artist is.** A name is not enough: MusicBrainz, which Lidarr knows
artists by, lists some under another main name (a composer under the Japanese
spelling, a rapper under a newer stage name) and has many namesakes. An
artist is identified by the songs of theirs in the library: the Deezer artist
of that name who has one of them (`deezer_artist`), then the MusicBrainz
artist whose entry links to that Deezer page (`musicbrainz_by_deezer`),
whatever their name there, or else the one of that name *or alias* who
recorded one of the songs (`musicbrainz_artist`). Without such a song in
common the artist is nobody, as a namesake's music is a stranger's.

**An album's songs.** `album_tracks` finds the release that is this album by
its title and the songs of it already here.

**An artist's songs.** `catalogue` lists their albums, EPs and singles, each
song once.
"""
import logging
import re
import time
import unicodedata
from collections import Counter
from typing import Callable, Dict, Iterable, List, Optional

import requests

logger = logging.getLogger('musicai.app')


MUSICBRAINZ = 'https://musicbrainz.org/ws/2/'
USER_AGENT = 'music-managarr/1.0 (https://github.com/Epik-Win/music-managarr)'
MUSICBRAINZ_TRIES, MUSICBRAINZ_PAUSE = 8, 1.1
DEEZER_PAUSE = 0.12               # between two requests: Deezer allows 50 in five seconds
# Other versions of a song rather than the song.
_VERSIONS = re.compile(r'\b(instrumental|karaoke|a\s?cap+ella|sped[ -]?up|slowed|nightcore|8d|live|remix|'
                       r'commentary|radio edit|extended mix)\b', re.IGNORECASE)


def is_other_version(title: str) -> bool:
    """A live, sped-up, instrumental... version rather than the song itself.
    The word counts in brackets, after a dash or as "Live at ..."; in the
    title proper ("Live Forever") it is just a word."""
    title = title or ''
    aside = re.findall(r'[(\[]([^)\]]*)', title) + re.split(r'\s[-–—]\s', title)[1:]
    return any(_VERSIONS.search(part) for part in aside) or bool(re.search(r'\blive (at|from|in|on)\b', title, re.I))


class Unavailable(Exception):
    """A service couldn't be asked: nothing is known, not "no such artist"."""


def norm(name: Optional[str]) -> str:
    """A name compared in any script: no case, accents or punctuation."""
    text = unicodedata.normalize('NFKD', unicodedata.normalize('NFKC', name or '').casefold())
    return re.sub(r'[\W_]+', '', ''.join(c for c in text if not unicodedata.combining(c)))


def plain_titles(titles: Iterable[str], limit: int = 8) -> List[str]:
    """Song titles without "(feat. ...)", "[...]" and the like, each once."""
    out: List[str] = []
    for title in titles:
        text = re.sub(r'\s*[(\[][^)\]]*[)\]]', '', title or '')
        text = re.sub(r'\s+(feat|ft)\.?\s.*$', '', text, flags=re.IGNORECASE).strip()
        if text and norm(text) not in {norm(t) for t in out}:
            out.append(text)
        if len(out) >= limit:
            break
    return out


# -- MusicBrainz ---------------------------------------------------------------------

def _quoted(text: str) -> str:
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _musicbrainz(entity: str, query: str, get: Callable, sleep: Callable) -> dict:
    """One MusicBrainz search."""
    return _ask_musicbrainz(entity, {'query': query, 'limit': 100}, get, sleep) or {}


def _ask_musicbrainz(path: str, params: dict, get: Callable, sleep: Callable) -> Optional[dict]:
    """One MusicBrainz request; None when it has no such thing. Its servers
    often turn requests away for a moment, so it is tried again, each time a
    little later."""
    error = ''
    for attempt in range(MUSICBRAINZ_TRIES):
        sleep(MUSICBRAINZ_PAUSE * (1 + attempt))
        try:
            response = get(MUSICBRAINZ + path, params={**params, 'fmt': 'json'},
                           headers={'User-Agent': USER_AGENT}, timeout=30)
            if response.status_code == 200:
                return response.json()
            if response.status_code == 404:
                return None
            error = f"HTTP {response.status_code}"
        except (requests.RequestException, ValueError) as exc:
            error = str(exc)
    raise Unavailable(f"MusicBrainz did not answer: {error[:120]}")


def musicbrainz_by_deezer(artist_id: Optional[int], get: Optional[Callable] = None,
                          sleep: Optional[Callable] = None) -> Optional[str]:
    """The MusicBrainz id of the artist whose entry there links to this Deezer
    artist's page; None when no entry does, or several do."""
    if not artist_id:
        return None
    page = _ask_musicbrainz('url', {'resource': f'https://www.deezer.com/artist/{artist_id}', 'inc': 'artist-rels'},
                            get or requests.get, sleep or time.sleep) or {}
    ids = {(r.get('artist') or {}).get('id') for r in page.get('relations') or []} - {None}
    return ids.pop() if len(ids) == 1 else None


def musicbrainz_artist(name: str, titles: Iterable[str], get: Optional[Callable] = None,
                       sleep: Optional[Callable] = None) -> Optional[str]:
    """The MusicBrainz id of the artist of this name or alias who recorded
    one of these songs; None when there is none."""
    get, sleep = get or requests.get, sleep or time.sleep
    wanted, songs = norm(name), plain_titles(titles)
    if not wanted or not songs:
        return None
    q = _quoted(name)
    found = _musicbrainz('artist/', f'artist:{q} OR alias:{q} OR sortname:{q}', get, sleep).get('artists') or []
    ids = [a['id'] for a in found
           if wanted in {norm(n) for n in [a.get('name'), a.get('sort-name')]
                         + [x.get('name') for x in a.get('aliases') or []]}][:25]
    if not ids:
        return None
    recordings = _musicbrainz('recording/', f"arid:({' OR '.join(ids)}) AND "
                              f"recording:({' OR '.join(_quoted(t) for t in songs)})", get, sleep).get('recordings') or []
    theirs: Dict[str, set] = {}
    known = {norm(t) for t in songs}
    for recording in recordings:
        title = {norm(t) for t in plain_titles([recording.get('title')])} & known
        for credit in recording.get('artist-credit') or []:
            artist = (credit.get('artist') or {}).get('id') if isinstance(credit, dict) else None
            if title and artist in ids:
                theirs.setdefault(artist, set()).update(title)
    return max(ids, key=lambda i: len(theirs.get(i, ()))) if theirs else None


# -- Deezer --------------------------------------------------------------------------

def _deezer(path: str, get: Callable, **params) -> dict:
    try:
        data = get(f'https://api.deezer.com{path}', params=params, timeout=20).json()
    except (requests.RequestException, ValueError) as exc:
        raise Unavailable(f"Deezer did not answer: {exc}")
    if data.get('error'):
        raise Unavailable(f"Deezer: {str(data['error'])[:120]}")
    return data


def deezer_artist(name: str, titles: Iterable[str], get: Optional[Callable] = None) -> Optional[int]:
    """Deezer's id of the artist of this name who has one of these songs.
    Plain words are searched for: Deezer's `artist:"..."` filter misses
    artists it has. When the first songs lead nowhere, the titles of the
    releases of Deezer's artists of that name are compared with all of them."""
    get, votes, titles = get or requests.get, Counter(), list(titles)
    for title in plain_titles(titles, 10):
        if votes and votes.most_common(1)[0][1] >= 2:
            break
        for track in _deezer('/search', get, q=f'{name} {title}', limit=25).get('data') or []:
            artist = track.get('artist') or {}
            if norm(artist.get('name')) == norm(name) and norm(title) in norm(track.get('title')):
                votes[artist['id']] += 1
                break
    if not votes and titles:
        known = {norm(t) for t in plain_titles(titles, len(titles))}
        for artist in _deezer('/search/artist', get, q=name, limit=10).get('data') or []:
            if norm(artist.get('name')) == norm(name):
                releases = _deezer(f"/artist/{artist['id']}/albums", get, limit=200).get('data') or []
                votes[artist['id']] = len({norm(t) for t in plain_titles([r.get('title') for r in releases], 200)} & known)
    best = votes.most_common(1)
    return best[0][0] if best and best[0][1] else None


# -- albums ---------------------------------------------------------------------------

def song_identity(title: str):
    """A song's title as album completion compares it: case, punctuation and
    "(feat. …)" ignored, versions ("Live", "Remix") kept apart."""
    from song_dedup import title_core, variant_labels
    return title_core(title), variant_labels(title)


_EDITION_WORDS = {'collectors', 'collector', 's', 'edition', 'deluxe', 'expanded', 'anniversary', 'remastered',
                  'remaster', 'version', 'special', 'bonus', 'track', 'tracks', 'super', 'complete', 'th'}


def same_album_title(candidate: str, album_title: str) -> bool:
    """A release title that is this album's: a fuzzy match, or the title
    followed only by edition words ("TIDE. COLLECTORS EDITION.")."""
    from lidarr_catalog import normalize_words, titles_match
    if titles_match(candidate, album_title)[0]:
        return True
    cand, mine = normalize_words(candidate), normalize_words(album_title)
    if not mine or not cand.startswith(mine + ' '):
        return False
    return all(w in _EDITION_WORDS or w.isdigit() or re.fullmatch(r'\d+(st|nd|rd|th)', w)
               for w in cand[len(mine) + 1:].split())


def album_tracks(artist: str, album_title: str, present: List[str], named: bool = False) -> List[dict]:
    """The songs ({'title', 'deezer_track'}) of the Deezer release that is this
    album: same artist, the same title (or that title plus edition words), and
    most of the songs already here on it (at least two, and 60 %). Releases
    come from an album search and from the artist's own discography (a search
    for a famous title returns mostly covers). The most songs found, then an
    exact title, then the shorter edition wins.

    With `named` the listener chose this very album: one song in common is
    enough on a release of exactly this title."""
    from lidarr_catalog import _title_as_written, name_similarity
    get = lambda url, **params: requests.get(url, params=params, timeout=15).json().get('data') or []
    try:
        found = get('https://api.deezer.com/search/album', q=f'artist:"{artist}" album:"{album_title}"', limit=10)
    except Exception as e:
        logger.debug(f"Deezer album search failed for {artist} - {album_title}: {e}")
        return []
    releases = {a['id']: a for a in found
                if name_similarity((a.get('artist') or {}).get('name', ''), artist) >= 0.85}
    for artist_id in {a['artist']['id'] for a in releases.values() if (a.get('artist') or {}).get('id')}:
        try:
            for a in get(f'https://api.deezer.com/artist/{artist_id}/albums', limit=200):
                releases.setdefault(a['id'], a)
        except Exception as e:
            logger.debug(f"Deezer discography failed for artist {artist_id}: {e}")
    have = {song_identity(t) for t in present}
    needed = max(2, -(-len(have) * 6 // 10))
    best = None
    candidates = [a for a in releases.values()
                  if a.get('record_type') != 'compile' and same_album_title(a.get('title', ''), album_title)]
    exact = lambda a: _title_as_written(a.get('title', '')) == _title_as_written(album_title)
    # An exact title and a full album first: only the first few track lists are fetched.
    candidates.sort(key=lambda a: (not exact(a), a.get('record_type') != 'album'))
    for item in candidates[:8]:
        try:
            tracks = [{'title': t['title'], 'deezer_track': t.get('id')}
                      for t in get(f"https://api.deezer.com/album/{item['id']}/tracks", limit=200) if t.get('title')]
        except Exception as e:
            logger.debug(f"Deezer track list failed for album {item.get('id')}: {e}")
            continue
        overlap = len(have & {song_identity(t['title']) for t in tracks})
        if not (named and exact(item) and overlap) and (overlap < min(needed, len(have)) or overlap < 2):
            continue
        rank = (overlap, exact(item), -len(tracks))
        if best is None or rank > best[0]:
            best = (rank, tracks)
    return best[1] if best else []


def album_tracklist(artist: str, album_title: str, present: List[str]) -> List[str]:
    """The titles of album_tracks()."""
    return [t['title'] for t in album_tracks(artist, album_title, present)]


# -- an artist's songs ------------------------------------------------------------------

def releases_of(artist_id: int, get: Optional[Callable] = None) -> List[dict]:
    """Every release Deezer lists for the artist."""
    get, found = get or requests.get, []
    while len(found) < 1000:
        page = _deezer(f'/artist/{artist_id}/albums', get, limit=200, index=len(found))
        found += page.get('data') or []
        if not page.get('next') or not page.get('data'):
            break
    return found


def catalogue(artist_id: int, name: str, limit: int = 500, get: Optional[Callable] = None,
              sleep: Callable = time.sleep) -> List[dict]:
    """The artist's songs, each once: {'artist', 'title', 'album',
    'deezer_track'}, at most `limit`. Albums come first, then EPs, then
    singles, a plain edition before a deluxe one and the most followed first,
    so a song is filed under its album rather than its single. Compilations
    and other versions of a song (live, sped up, instrumental…) are left out.
    A song on their release that is credited to somebody else keeps that name."""
    get, songs, seen = get or requests.get, [], set()
    kinds = {'album': 0, 'ep': 1, 'single': 2}
    special = lambda title: bool(set(re.findall(r'[a-z]+', (title or '').casefold())) & _EDITION_WORDS - {'s', 'th'})
    releases = [r for r in releases_of(artist_id, get)
                if r.get('record_type') != 'compile' and not is_other_version(r.get('title'))]
    releases.sort(key=lambda r: (kinds.get(r.get('record_type'), 3), special(r.get('title')), -(r.get('fans') or 0)))
    for release in releases:
        if len(songs) >= limit:
            break
        sleep(DEEZER_PAUSE)
        for track in _deezer(f"/album/{release['id']}/tracks", get, limit=200).get('data') or []:
            title = track.get('title') or ''
            identity = song_identity(title)
            if not title or is_other_version(title) or identity in seen:
                continue
            seen.add(identity)
            songs.append({'artist': (track.get('artist') or {}).get('name') or name, 'title': title,
                          'album': release.get('title') or '', 'deezer_track': track.get('id')})
    return songs[:limit]
