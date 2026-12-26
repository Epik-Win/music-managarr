"""Which artists Lidarr may download from: the pinned ones, and nobody else.

Lidarr adds an artist whenever it recognises that artist's files in its root
folder, and "monitored" means "download everything this artist releases".
With the whole library in Lidarr's root, every artist in it would get their
discography downloaded. So the root folders' monitoring defaults are held at
"none", and only the artists somebody pinned (pins.py) are monitored
(`keep_only`).

A pinned artist (`want_everything`) gets a metadata profile of its own
(albums, EPs and singles), as the usual studio-albums-only profile hides
singles; all their releases are monitored and the ones missing songs are
searched for, once. New releases follow by themselves while the artist stays
monitored. An album that loses its monitoring later (a song of it was deleted)
is not asked for again.
"""
import logging
import os
import time
from typing import Callable, Iterable, List, Optional, Set, Tuple

import requests

from discography import Unavailable, musicbrainz_artist, musicbrainz_by_deezer, norm

logger = logging.getLogger('musicai.pins')

PROFILE = 'MusicAI pinned'
PRIMARY_TYPES, SECONDARY_TYPES = {'Album', 'EP', 'Single'}, {'Studio', 'Soundtrack'}
REFRESH_TIMEOUT = 600
# An artist with more releases than this (a classical composer has thousands,
# recorded by everyone) is left to MusicAI, which takes the best-known songs.
MAX_RELEASES = 150


class LidarrArtists:
    """The Lidarr calls pinned artists need."""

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
        identifies by the songs here."""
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
        """PROFILE's id; made from an existing profile when missing."""
        profiles = self.call('GET', 'metadataprofile')
        for profile in profiles:
            if profile['name'] == PROFILE:
                return profile['id']
        base = next((p for p in profiles if p['name'] == 'Standard'), profiles[0])
        new = {k: v for k, v in base.items() if k != 'id'}
        new['name'] = PROFILE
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

    def want_everything(self, artist: dict, root_folder: str) -> Tuple[Optional[int], int]:
        """Monitor the artist and all their releases, and search for the ones
        that miss songs: (Lidarr's id of the artist, releases searched for).
        The id is None when there are more than MAX_RELEASES. The artist is
        not monitored while their releases are read; a failure leaves them so."""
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
        current.update(monitored=False, monitorNewItems='none', metadataProfileId=profile)
        # An artist Lidarr picked up from an import may be rooted in another
        # folder; what it fetches has to land in the library. Files already
        # on disk stay where they are (moveFiles=false).
        if (current.get('rootFolderPath') or root_folder).rstrip('/') != root_folder.rstrip('/'):
            folder = os.path.basename((current.get('path') or '').rstrip('/')) or current.get('artistName')
            current.update(rootFolderPath=root_folder, path=os.path.join(root_folder, folder))
        self.call('PUT', path, json=current, params={'moveFiles': 'false'})
        if not self.refresh(artist_id):
            raise Unavailable(f"Lidarr could not read the releases of {current.get('artistName')}")
        albums = self.call('GET', 'album', params={'artistId': artist_id})
        if len(albums) > MAX_RELEASES:
            return None, 0
        unmonitored = [a['id'] for a in albums if not a.get('monitored')]
        if unmonitored:
            self.call('PUT', 'album/monitor', json={'albumIds': unmonitored, 'monitored': True})
        current = self.call('GET', path)
        current.update(monitored=True, monitorNewItems='all')
        self.call('PUT', path, json=current, params={'moveFiles': 'false'})
        today = time.strftime('%Y-%m-%d', time.gmtime())
        missing = [a['id'] for a in albums if '' < str(a.get('releaseDate') or '')[:10] <= today
                   and (a.get('statistics') or {}).get('percentOfTracks', 0) < 100]
        if missing:
            self.call('POST', 'command', json={'name': 'AlbumSearch', 'albumIds': missing})
        return artist_id, len(missing)

    def keep_only(self, artist_ids: Set[int]) -> int:
        """Monitor these artists and no other (files untouched), and hold the
        root folders' defaults at "none". Returns how many were unmonitored."""
        for folder in self.call('GET', 'rootfolder'):
            if folder.get('defaultMonitorOption') != 'none' or folder.get('defaultNewItemMonitorOption') != 'none':
                folder.update(defaultMonitorOption='none', defaultNewItemMonitorOption='none')
                self.call('PUT', f"rootfolder/{folder['id']}", json=folder)
                logger.info(f"[LIDARR] Root folder {folder.get('path')}: new artists are now added unmonitored")
        self._artists = None
        artists = self.artists()
        off = [a['id'] for a in artists if a.get('monitored') and a['id'] not in artist_ids]
        on = [a['id'] for a in artists if not a.get('monitored') and a['id'] in artist_ids]
        for ids, state in ((off, {'monitored': False, 'monitorNewItems': 'none'}),
                           (on, {'monitored': True, 'monitorNewItems': 'all'})):
            if ids:
                self.call('PUT', 'artist/editor', json=dict(state, artistIds=ids))
        if off or on:
            logger.info(f"[LIDARR] Only pinned artists are monitored ({len(artist_ids)}): "
                        f"{len(off)} unmonitored, {len(on)} monitored again")
        return len(off)
