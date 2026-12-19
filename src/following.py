"""Following a listener's favourite artists: their recent releases, nothing older.

The goal is songs the listener will play, not complete discographies. For
each of a listener's taste groups the cycle follows TOP_ARTISTS_PER_GROUP (1)
favourite artist, and following means: what that artist released in the last
FOLLOW_RELEASE_DAYS days, and what they release from then on.

**Who the artist is.** A name is not enough: MusicBrainz, which Lidarr knows
artists by, lists some under another main name (a composer under the Japanese
spelling, a rapper under a newer stage name) and has many namesakes. An
artist is identified by the songs of theirs in the library, the listener's
favourites first: the Deezer artist of that name who has one of them
(`deezer_artist`), then the MusicBrainz artist whose entry links to that Deezer
page (`musicbrainz_by_deezer`), whatever their name there, or else the one of
that name *or alias* who recorded one of the songs (`musicbrainz_artist`).
Without such a song in common nobody is followed, as following a namesake
would download a stranger's music.

**Where the releases come from.**

- Lidarr (`Lidarr.follow`) tracks albums, EPs and singles of the artist with
  a metadata profile of its own (FOLLOWED_PROFILE), so other artists' singles
  don't appear in Lidarr. Only releases inside the window are monitored;
  everything older is unmonitored, so nothing searches for it.
- Singles are rarely on torrent or Usenet indexers, and some artists are not
  in MusicBrainz at all. `recent_songs` lists an artist's recent songs on
  Deezer, the most popular first within a release, and the cycle downloads
  the ones missing from the library (FOLLOW_SONGS per artist at most) as its
  own picks, on probation like any other.
"""
import logging
import os
import re
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import requests

logger = logging.getLogger('musicai.app')


def _env_int(name: str, default: int, low: int = 0) -> int:
    try:
        return max(low, int(os.environ.get(name, default)))
    except ValueError:
        return default


RELEASE_DAYS = _env_int('FOLLOW_RELEASE_DAYS', 60, 1)
SONGS_PER_ARTIST = _env_int('FOLLOW_SONGS', 5)
FOLLOWED_PROFILE = 'MusicAI followed'
PRIMARY_TYPES, SECONDARY_TYPES = {'Album', 'EP', 'Single'}, {'Studio', 'Soundtrack'}
MUSICBRAINZ = 'https://musicbrainz.org/ws/2/'
USER_AGENT = 'music-managarr/1.0 (https://github.com/Epik-Win/music-managarr)'
MUSICBRAINZ_TRIES, MUSICBRAINZ_PAUSE = 8, 1.1
REFRESH_TIMEOUT = 600
# Other versions of a song rather than a new one.
_VERSIONS = re.compile(r'\b(instrumental|karaoke|a\s?cap+ella|sped[ -]?up|slowed|nightcore|8d|live|remix|'
                       r'commentary|radio edit|extended mix)\b', re.IGNORECASE)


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


def _new_recording(track_id: int, released: str, get: Callable) -> bool:
    """False for an old song on a new release (a reissue, an anniversary
    edition): its ISRC, "CC-XXX-YY-NNNNN", holds the year it was registered.
    A song registered in the year before its release is new."""
    isrc = re.sub(r'\W', '', str(_deezer(f'/track/{track_id}', get).get('isrc') or ''))
    if not re.fullmatch(r'[A-Za-z]{2}\w{3}\d{7}', isrc):
        return True
    age = (int(released[2:4]) - int(isrc[5:7])) % 100
    return age <= 1 or age >= 98


def recent_songs(artist_id: int, name: str, days: int = RELEASE_DAYS, get: Optional[Callable] = None,
                 today: Optional[datetime] = None, owned: Callable[[str, str], bool] = lambda artist, title: False,
                 limit: Optional[int] = None) -> List[dict]:
    """The artist's songs released in the last `days` days that aren't
    `owned(artist, title)`, at most `limit`: newest release first, the most
    popular first within one. Old songs on a new release, other versions of a
    song (live, sped up, instrumental...) and compilations are left out."""
    get, today = get or requests.get, today or datetime.now(timezone.utc)
    first, last = (today - timedelta(days=days)).date().isoformat(), today.date().isoformat()
    releases = [r for r in _deezer(f'/artist/{artist_id}/albums', get, limit=200).get('data') or []
                if first <= str(r.get('release_date') or '') <= last and r.get('record_type') != 'compile'
                and not _VERSIONS.search(r.get('title') or '')]
    songs, seen = [], set()
    for release in sorted(releases, key=lambda r: r['release_date'], reverse=True):
        tracks = _deezer(f"/album/{release['id']}/tracks", get, limit=100).get('data') or []
        for track in sorted(tracks, key=lambda t: -(t.get('rank') or 0)):
            title = track.get('title') or ''
            identity = ''.join(norm(t) for t in plain_titles([title])) or norm(title)
            if not title or _VERSIONS.search(title) or identity in seen:
                continue
            seen.add(identity)
            # A song they are featured on is another artist's, and found,
            # tagged and filed under that artist's name.
            artist = (track.get('artist') or {}).get('name') or name
            if (owned(artist, title) or owned(name, title)
                    or not _new_recording(track['id'], release['release_date'], get)):
                continue
            songs.append({'artist': artist, 'title': title, 'album': release.get('title') or 'Unknown',
                          'released': release['release_date']})
            if limit is not None and len(songs) >= limit:
                return songs
    return songs


# -- Lidarr --------------------------------------------------------------------------

class Lidarr:
    """The Lidarr calls following needs."""

    def __init__(self, url: str, api_key: str, session=None, sleep: Callable = time.sleep):
        self.url, self.headers = url.rstrip('/'), {'X-Api-Key': api_key}
        self.session, self.sleep = session or requests, sleep
        self._artists: Optional[List[dict]] = None

    def call(self, method: str, path: str, **kwargs):
        response = self.session.request(method, f'{self.url}/api/v1/{path}', headers=self.headers,
                                        timeout=kwargs.pop('timeout', 120), **kwargs)
        response.raise_for_status()
        return response.json() if response.content else None

    def artists(self) -> List[dict]:
        if self._artists is None:
            self._artists = self.call('GET', 'artist')
        return self._artists

    def find(self, name: str, titles: Iterable[str], deezer_id: Optional[int] = None) -> Optional[dict]:
        """Lidarr's record of the artist, or None when it has no such artist:
        the one of this name whose files are in the library, else the one
        MusicBrainz links to their Deezer page (`deezer_id`), else the one it
        identifies by the listener's songs."""
        for artist in self.artists():
            if norm(artist.get('artistName')) == norm(name) and (artist.get('statistics') or {}).get('trackFileCount'):
                return artist
        mbid = musicbrainz_by_deezer(deezer_id) or musicbrainz_artist(name, titles)
        if not mbid:
            return None
        known = next((a for a in self.artists() if a.get('foreignArtistId') == mbid), None)
        if known:
            return known
        for result in self.call('GET', 'search', params={'term': f'lidarr:{mbid}'}) or []:
            artist = result.get('artist') if isinstance(result, dict) else None
            if artist and 'album' not in result and artist.get('foreignArtistId') == mbid:
                return artist
        return None

    def profile_id(self) -> int:
        """FOLLOWED_PROFILE's id; made from an existing profile when missing."""
        profiles = self.call('GET', 'metadataprofile')
        for profile in profiles:
            if profile['name'] == FOLLOWED_PROFILE:
                return profile['id']
        base = next((p for p in profiles if p['name'] == 'Standard'), profiles[0])
        new = {k: v for k, v in base.items() if k != 'id'}
        new['name'] = FOLLOWED_PROFILE
        for kind, allowed in (('primaryAlbumTypes', PRIMARY_TYPES), ('secondaryAlbumTypes', SECONDARY_TYPES)):
            new[kind] = [dict(t, allowed=t['albumType']['name'] in allowed) for t in base[kind]]
        return self.call('POST', 'metadataprofile', json=new)['id']

    def refresh(self, artist_id: int) -> bool:
        """Have Lidarr read the artist's releases again, and wait for it."""
        command = self.call('POST', 'command', json={'name': 'RefreshArtist', 'artistId': artist_id})
        deadline = time.monotonic() + REFRESH_TIMEOUT
        while time.monotonic() < deadline:
            status = self.call('GET', f"command/{command['id']}").get('status')
            if status == 'completed':
                return True
            if status in ('failed', 'aborted', 'cancelled', 'orphaned'):
                return False
            self.sleep(2)
        return False

    def follow(self, artist: dict, root_folder: str, days: int = RELEASE_DAYS,
               today: Optional[datetime] = None) -> Tuple[str, int]:
        """Follow the artist for recent releases only: (MusicBrainz id,
        Lidarr id). The artist is not monitored while their releases are read
        with the followed profile, so nothing old is wanted even for a moment;
        a failure leaves them unmonitored."""
        profile, quality = self.profile_id(), artist.get('qualityProfileId') or 1
        if artist.get('id'):
            current = self.call('GET', f"artist/{artist['id']}")
        else:
            current = self.call('POST', 'artist', json={
                'foreignArtistId': artist['foreignArtistId'], 'artistName': artist.get('artistName'),
                'monitored': False, 'monitorNewItems': 'none', 'qualityProfileId': quality,
                'metadataProfileId': profile, 'rootFolderPath': root_folder, 'albumFolder': True,
                'addOptions': {'monitor': 'none', 'searchForMissingAlbums': False}})
        artist_id, path = current['id'], f"artist/{current['id']}"
        ready = (current.get('monitored') and current.get('monitorNewItems') == 'new'
                 and current.get('metadataProfileId') == profile)
        if not ready:
            current.update(monitored=False, monitorNewItems='none', metadataProfileId=profile)
            # An artist Lidarr picked up from an import may be rooted in
            # another folder; what it fetches has to land in the library.
            # Files already on disk stay where they are (moveFiles=false).
            if (current.get('rootFolderPath') or root_folder).rstrip('/') != root_folder.rstrip('/'):
                folder = os.path.basename((current.get('path') or '').rstrip('/')) or current.get('artistName')
                current.update(rootFolderPath=root_folder, path=os.path.join(root_folder, folder))
            self.call('PUT', path, json=current, params={'moveFiles': 'false'})
            if not self.refresh(artist_id):
                raise Unavailable(f"Lidarr could not read the releases of {current.get('artistName')}")
        self.want_recent(artist_id, days, today)
        if not ready:
            current = self.call('GET', path)
            current.update(monitored=True, monitorNewItems='new')
            self.call('PUT', path, json=current, params={'moveFiles': 'false'})
        return current['foreignArtistId'], artist_id

    def want_recent(self, artist_id: int, days: int = RELEASE_DAYS, today: Optional[datetime] = None) -> List[str]:
        """Monitor the artist's releases of the last `days` days (and the
        announced ones) and nothing older; search for the recent ones that
        miss songs. Returns the recent titles."""
        since = ((today or datetime.now(timezone.utc)) - timedelta(days=days)).date().isoformat()
        albums = self.call('GET', 'album', params={'artistId': artist_id})
        recent = [a for a in albums if str(a.get('releaseDate') or '')[:10] >= since]
        for monitored, changed in ((True, [a for a in recent if not a.get('monitored')]),
                                   (False, [a for a in albums if a not in recent and a.get('monitored')])):
            if changed:
                self.call('PUT', 'album/monitor', json={'albumIds': [a['id'] for a in changed], 'monitored': monitored})
        now = (today or datetime.now(timezone.utc)).date().isoformat()
        missing = [a['id'] for a in recent if str(a['releaseDate'])[:10] <= now
                   and (a.get('statistics') or {}).get('percentOfTracks', 0) < 100]
        if missing:
            self.call('POST', 'command', json={'name': 'AlbumSearch', 'albumIds': missing})
        return [a.get('title') or '' for a in recent]
