"""Where songs like a loved song come from, besides Last.fm.

- **YouTube Music's song radio**: the endless mix YouTube Music plays after a
  song, made from what its listeners play next. It stays close to the song's
  kind of music (a game soundtrack leads to other soundtracks, a rock classic
  to other rock), which suits taste groups. No account or key is needed.
- **Deezer's artist radio**: a mix of the artist's songs and those of
  similar artists, from Deezer's public API.
- **Deezer's related artists**: the artists Deezer lists with an artist,
  used next to Plex's similar artists.

Each lookup returns songs best first as {'artist', 'title', 'album',
'source'}; a service that keeps failing is left alone for the rest of the
cycle (FAILURES_BEFORE_PAUSE), so an outage costs a few seconds, not one
timeout per loved song. Answers are kept for the cycle, as the same artist is
often asked for more than once.
"""
import logging
import re
import threading
from typing import Callable, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger('musicai.app')

FAILURES_BEFORE_PAUSE = 3
YTMUSIC_RADIO_SONGS = 25
DEEZER_RADIO_SONGS = 15
DEEZER_RADIO_WEIGHT = 0.8         # an artist's radio says less about one song than the song's own radio
TIMEOUT = 20


def _key(name: Optional[str]) -> str:
    import taste
    return taste.artist_key(name)


class _Service:
    """Counts a service's failures in a row; after FAILURES_BEFORE_PAUSE it is paused."""

    def __init__(self, name: str):
        self.name, self.failures, self.paused = name, 0, False

    def ok(self) -> None:
        self.failures = 0

    def failed(self, exc: Exception) -> None:
        self.failures += 1
        logger.debug(f"{self.name} lookup failed: {exc}")
        if self.failures >= FAILURES_BEFORE_PAUSE and not self.paused:
            self.paused = True
            logger.warning(f"⚠️ {self.name} failed {self.failures} times in a row; not asked again this cycle")


class SimilarSongs:
    """Songs like a loved song from every source: `lastfm(artist, title)`
    (Last.fm's similar songs, or [] when Last.fm can't be asked), YouTube
    Music's song radio and Deezer's artist radio. Call it as
    `lookup(artist, title)`."""

    def __init__(self, lastfm: Optional[Callable[[str, str], List[dict]]] = None,
                 ytmusic_factory: Optional[Callable[[], object]] = None, get: Callable = requests.get):
        self.lastfm = lastfm
        self._ytmusic_factory = ytmusic_factory
        self._ytmusic = None
        self._get = get
        self.youtube = _Service('YouTube Music')
        self.deezer = _Service('Deezer')
        self._artist_ids: Dict[str, Optional[int]] = {}
        self._radios: Dict[int, List[dict]] = {}
        self._related: Dict[str, List[str]] = {}
        self._lock = threading.Lock()

    def __call__(self, artist: str, title: str) -> List[dict]:
        found: List[dict] = []
        if self.lastfm is not None:
            try:
                found += [dict(r, source='lastfm_similar') for r in self.lastfm(artist, title) or []]
            except Exception as exc:
                logger.debug(f"Last.fm lookup failed: {exc}")
        found += self.song_radio(artist, title)
        found += self.artist_radio(artist)
        return found

    # -- YouTube Music ------------------------------------------------------------

    def _yt(self):
        if self._ytmusic is None:
            if self._ytmusic_factory is not None:
                self._ytmusic = self._ytmusic_factory()
            else:
                from ytmusicapi import YTMusic
                self._ytmusic = YTMusic()
        return self._ytmusic

    def song_radio(self, artist: str, title: str, limit: int = YTMUSIC_RADIO_SONGS, sure: bool = False) -> List[dict]:
        """YouTube Music's radio of the song: the song found by artist and title
        (a result by that artist preferred; `sure`: only such a one), then the
        songs its radio plays."""
        if self.youtube.paused:
            return []
        try:
            yt = self._yt()
            results = [r for r in yt.search(f"{artist} {title}", filter='songs', limit=5) or [] if r.get('videoId')]
            if not results:
                self.youtube.ok()
                return []
            want = _key(artist)
            seed = next((r for r in results if any(_key(a.get('name')) == want for a in r.get('artists') or [])),
                        None if sure else results[0])
            if seed is None:
                self.youtube.ok()
                return []
            radio = yt.get_watch_playlist(videoId=seed['videoId'], radio=True, limit=limit + 1)
            self.youtube.ok()
        except Exception as exc:
            self.youtube.failed(exc)
            return []
        out = []
        for track in (radio or {}).get('tracks') or []:
            if track.get('videoId') == seed['videoId'] or track.get('videoType') == 'MUSIC_VIDEO_TYPE_UGC':
                continue                    # the seed itself, or an upload by anyone
            names = [a.get('name') for a in track.get('artists') or [] if a.get('name')]
            title = clean_title(track.get('title'), names[0] if names else '')
            if not names or not title:
                continue
            album = track.get('album') or {}
            out.append({'artist': names[0], 'title': title,
                        'album': (album.get('name') if isinstance(album, dict) else None) or 'Unknown',
                        'source': 'ytmusic_radio'})
            if len(out) >= limit:
                break
        return out

    # -- Deezer -------------------------------------------------------------------

    def _deezer(self, path: str, **params) -> Optional[dict]:
        if self.deezer.paused:
            return None
        try:
            data = self._get(f'https://api.deezer.com{path}', params=params, timeout=TIMEOUT).json()
        except Exception as exc:
            self.deezer.failed(exc)
            return None
        if isinstance(data, dict) and data.get('error'):
            self.deezer.failed(RuntimeError(str(data['error'])[:200]))
            return None
        self.deezer.ok()
        return data

    def _artist_id(self, name: str) -> Optional[int]:
        """Deezer's id of the artist of exactly this name (as artist_key reads it)."""
        want = _key(name)
        with self._lock:
            if want in self._artist_ids:
                return self._artist_ids[want]
        data = self._deezer('/search/artist', q=name, limit=5)
        if data is None:
            return None
        match = next((a for a in data.get('data') or [] if _key(a.get('name')) == want), None)
        with self._lock:
            self._artist_ids[want] = match.get('id') if match else None
        return self._artist_ids[want]

    def artist_radio(self, artist: str, limit: int = DEEZER_RADIO_SONGS) -> List[dict]:
        """Deezer's radio of the artist, without the artist's own songs."""
        artist_id = self._artist_id(artist)
        if not artist_id:
            return []
        if artist_id not in self._radios:
            data = self._deezer(f'/artist/{artist_id}/radio', limit=50)
            self._radios[artist_id] = (data or {}).get('data') or []
        own, out = _key(artist), []
        for track in self._radios[artist_id]:
            name = (track.get('artist') or {}).get('name')
            if not name or not track.get('title') or _key(name) == own:
                continue
            out.append({'artist': name, 'title': track['title'],
                        'album': (track.get('album') or {}).get('title') or 'Unknown',
                        'source': 'deezer_artist_radio', 'weight': DEEZER_RADIO_WEIGHT})
            if len(out) >= limit:
                break
        return out

    def related_artists(self, name: str, limit: int = 10) -> List[str]:
        """The artists Deezer lists with this one, closest first."""
        want = _key(name)
        if want in self._related:
            return self._related[want]
        artist_id = self._artist_id(name)
        data = self._deezer(f'/artist/{artist_id}/related', limit=limit) if artist_id else None
        self._related[want] = [a.get('name') for a in (data or {}).get('data') or [] if a.get('name')][:limit]
        return self._related[want]


_VIDEO_WORDS = re.compile(r'\s*[\(\[][^\)\]]*\b(official|video|audio|lyrics?|visuali[sz]er|hd|4k|mv)\b[^\)\]]*[\)\]]',
                          re.IGNORECASE)


def clean_title(title: Optional[str], artist: str) -> str:
    """A music video's title as the song's: "Artist - Song (Official Video)"
    becomes "Song"."""
    title = str(title or '').strip()
    if artist and title.casefold().startswith(artist.casefold() + ' - '):
        title = title[len(artist) + 3:]
    return _VIDEO_WORDS.sub('', title).strip(' -')


def lastfm_refused(error: Exception) -> Tuple[bool, str]:
    """(True, why) when Last.fm refuses the key itself rather than one song:
    an invalid or suspended key, or a method its owner needs Last.fm Pro for
    (error 33). Asking again won't help until the key changes."""
    text = str(error)
    for marker, why in (('Pro Required', "the key's owner needs a Last.fm Pro subscription"),
                        ('Invalid API key', 'the API key is invalid'),
                        ('Suspended API key', 'the API key is suspended')):
        if marker.casefold() in text.casefold():
            return True, why
    return False, ''
