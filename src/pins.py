"""What listeners pin in Plexamp: a pinned album is completed, a pinned
artist's whole catalogue is downloaded, a pinned playlist grows by a song a
night (pinned_playlists.py).

Plexamp 4.75 and later pins albums, artists, playlists and more to the top of
its Home. Plex keeps each listener's pins in their plex.tv account, as the
setting "Pins": a list of at most 50 items, each with the server it is from,
its Plex key, type and names. Everybody's list is theirs alone:

- the server owner's is read with PLEX_TOKEN;
- everybody else's only once they allow it (`/pins` in Discord): they sign in
  at plex.tv themselves and MusicAI keeps the access Plex gives it
  (`start_sign_in`, `finish_sign_in`). Plex knows no smaller permission than
  the whole account, so it is used for this one question and nothing else, and
  `forget` gives it back. A listener who allows nothing has no pins here.

`sync` reads the lists, and for a new pin, and once a day for each old one,
works out which songs the library still lacks:

- **An album**: the songs of the release (discography.album_tracks) that
  aren't in the pinned album.
- **An artist**: Lidarr is asked first for everything they released
  (lidarr_artists), as it finds whole albums in better quality. What is still
  missing LIDARR_HEAD_START_HOURS later, or at once without Lidarr, comes from
  discography.catalogue, at most ARTIST_SONGS songs.

The Discord bot downloads the waiting songs in the background, one at a time
(discord_bot.pinned_music). A song that was downloaded once is never asked for
again, so deleting one from a pinned album sticks. Nothing is downloaded while
less than MIN_FREE_GB is free.

While something is pinned the library review deletes none of its songs
(`kept_by`), and its songs lean liked (`references`, taste.py): an unrated
album or artist counts as rated 5★. Unpinned, its waiting songs are dropped,
Lidarr stops looking, and the songs already here are judged like any other.

A list that can't be read changes nothing: only an answer from Plex says that
a pin is gone. Pinned songs and stations are left alone.

Kept in DATA_DIR/pins.json; the access listeners gave, in
DATA_DIR/pins_access.json, readable by its owner only.
"""
import fcntl
import json
import logging
import os
import shutil
import time
import uuid
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlencode

import requests

import users
from discography import Unavailable, album_tracks, catalogue, deezer_artist, norm, song_identity

logger = logging.getLogger('musicai.pins')

PLEX = 'https://plex.tv/api/v2'
PRODUCT = 'MusicAI pins'


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


ENABLED = os.environ.get('ENABLE_PINS', 'true').strip().lower() == 'true'
CHECK_MINUTES = max(1, _env_int('PINS_CHECK_MINUTES', 15))
ARTIST_SONGS = _env_int('PINNED_ARTIST_SONGS', 500)
MIN_FREE_GB = _env_int('PINS_MIN_FREE_GB', 50)
LIDARR_HEAD_START_HOURS = _env_int('PINS_LIDARR_HOURS', 24)
AGAIN_HOURS = 24
MONITORING_HOURS = 6
MAX_TRIES = 3
KINDS = ('album', 'artist', 'playlist')


# -- files ---------------------------------------------------------------------------

def _path(name: str) -> str:
    return os.path.join(os.environ.get('DATA_DIR', '/app/data'), name)


def _load(name: str) -> dict:
    """A file that is there but can't be read is an error, never "nothing is
    pinned": the library review would delete what is."""
    try:
        with open(_path(name), encoding='utf-8') as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{name} holds no pins")
    return data


@contextmanager
def _editing(name: str):
    path = _path(name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(name)
        yield data
        with os.fdopen(os.open(path + '.tmp', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(path + '.tmp', path)


def editing():
    return _editing('pins.json')


def load() -> Dict[str, dict]:
    """{Plex user: {'pins': {id: pin}, 'readable': bool, 'read': epoch}}"""
    return {k: v for k, v in _load('pins.json').items() if isinstance(v, dict) and not k.startswith('_')}


# -- access to a listener's list -----------------------------------------------------

def _client() -> str:
    """The number Plex knows MusicAI by; made once."""
    known = _load('pins_access.json').get('_client')
    if known:
        return known
    with _editing('pins_access.json') as data:
        return data.setdefault('_client', str(uuid.uuid4()))


def _headers(token: str = '') -> dict:
    headers = {'Accept': 'application/json', 'X-Plex-Product': PRODUCT, 'X-Plex-Client-Identifier': _client()}
    return dict(headers, **{'X-Plex-Token': token}) if token else headers


def _account(token: str) -> dict:
    answer = requests.get(f'{PLEX}/user', headers=_headers(token), timeout=20)
    answer.raise_for_status()
    return answer.json()


def start_sign_in() -> dict:
    """A sign-in at plex.tv: {'id', 'code', 'address'}, good for some minutes."""
    answer = requests.post(f'{PLEX}/pins', headers=_headers(), data={'strong': 'true'}, timeout=20)
    answer.raise_for_status()
    pin = answer.json()
    return {'id': int(pin['id']), 'code': str(pin['code']), 'address': 'https://app.plex.tv/auth#?' + urlencode({
        'clientID': _client(), 'code': pin['code'], 'context[device][product]': PRODUCT})}


def finish_sign_in(sign_in: dict, plex_user: str) -> str:
    """'waiting' until somebody signed in, then 'allowed'; 'other' when it was
    another account than this listener's, whose access is given back at once
    ('other, not given back' while Plex hasn't confirmed that)."""
    answer = requests.get(f"{PLEX}/pins/{sign_in['id']}", params={'code': sign_in['code']}, headers=_headers(), timeout=20)
    if answer.status_code == 404:
        return 'expired'
    answer.raise_for_status()
    token = answer.json().get('authToken')
    if not token:
        return 'waiting'
    person = _account(token)
    theirs = SimpleNamespace(username=person.get('username'), email=person.get('email'), title='')
    if users.plex_user_named(plex_user, [theirs]) is None:
        with _editing('pins_access.json') as data:
            data.setdefault('_returned', []).append(token)
        return 'other' if give_back() else 'other, not given back'
    with _editing('pins_access.json') as data:
        data[plex_user] = {'token': token, 'uuid': person['uuid'], 'since': time.time()}
    return 'allowed'


def give_back() -> bool:
    """Sign out of every access that was withdrawn; True once Plex confirmed
    them all. One it didn't confirm is kept for the next try and used for
    nothing else."""
    gone = set()
    for token in _load('pins_access.json').get('_returned', []):
        try:
            answer = requests.delete(f'{PLEX}/users/signout', headers=_headers(token), timeout=20)
            if answer.status_code != 401:              # 401: it is no access any more
                answer.raise_for_status()
            gone.add(token)
        except requests.RequestException as exc:
            logger.warning(f"Plex access not given back yet: {type(exc).__name__}")
    with _editing('pins_access.json') as data:         # one withdrawn meanwhile stays on the list
        data['_returned'] = [t for t in data.get('_returned', []) if t not in gone]
        return not data['_returned']


def forget(plex_user: str) -> bool:
    """The listener no longer lets their pins be read. Whether Plex confirmed
    that the access is gone."""
    with _editing('pins_access.json') as data:
        access = data.pop(plex_user, None)
        if access:
            data.setdefault('_returned', []).append(access['token'])
    with editing() as data:
        data.pop(plex_user, None)
        data.pop('_monitored', None)
    return give_back()


def everyone() -> List[str]:
    """The Plex users of the mapping, the server's owner first."""
    return users.plex_usernames(users.load_wizarr_mapping() or {})


def is_owner(plex_user: str) -> bool:
    return plex_user == next(iter(everyone()), None)


def may_read(plex_user: str) -> bool:
    """Whether this listener allowed their list to be read."""
    return bool(_load('pins_access.json').get(plex_user))


def access_of(plex_user: str) -> Optional[Tuple[str, str]]:
    """(token, account) to read this listener's list with; None without leave."""
    if is_owner(plex_user):
        import plex_auth
        token = plex_auth.admin_token()
        owner = _account(token)
        theirs = SimpleNamespace(username=owner.get('username'), email=owner.get('email'), title='')
        return (token, owner['uuid']) if users.plex_user_named(plex_user, [theirs]) else None
    access = _load('pins_access.json').get(plex_user)
    return (access['token'], access['uuid']) if access else None


def read_list(token: str, account: str, had_some: bool = False) -> Optional[List[dict]]:
    """The items of the account's setting "Pins"; None when it can't be read.
    An account that never pinned anything has no such setting; for one that
    did (`had_some`) that is no answer, as unpinning leaves an empty list."""
    try:
        answer = requests.get(f'{PLEX}/user/settings', params={'uuid': account, 'key': 'Pins'},
                              headers=_headers(token), timeout=20)
        if answer.status_code == 404:
            errors = answer.json().get('errors') or [{}]
            return [] if errors[0].get('code') == 1002 and not had_some else None
        answer.raise_for_status()
        items = answer.json().get('data')
    except (requests.RequestException, ValueError, AttributeError) as exc:
        logger.warning(f"Pins not read: {type(exc).__name__}")
        return None
    return items if isinstance(items, list) else None


def pinned_music(items: Iterable[dict], server: str) -> Dict[str, dict]:
    """{id: pin} of the pinned albums, artists and playlists of this server."""
    out = {}
    for item in items:
        if not isinstance(item, dict) or item.get('type') not in KINDS or item.get('radio'):
            continue
        # The server's id alone, or as server://<id>/...
        if server not in str(item.get('source') or '').split('/') or not item.get('ratingKey'):
            continue
        if item['type'] == 'playlist':
            if item.get('playlistType') in (None, 'audio'):
                out[f"playlist:{item['ratingKey']}"] = {
                    'type': 'playlist', 'artist': '', 'album': '', 'title': item.get('title') or '', 'guid': '',
                    'key': str(item['ratingKey']), 'pinned': item.get('addedAt') or 0}
            continue
        album = item['type'] == 'album'
        artist = (item.get('parentTitle') if album else item.get('title')) or ''
        # Plex's own id of the album or artist outlasts its key, which
        # changes when the library reads it anew.
        pin_id = item.get('guid') or f"{item['type']}:{norm(artist)}:{norm(item.get('title')) if album else ''}"
        out[pin_id] = {'type': item['type'], 'artist': artist, 'album': item.get('title') if album else '',
                       'key': str(item['ratingKey']), 'guid': item.get('guid') or '', 'pinned': item.get('addedAt') or 0}
    return out


# -- what a pin still lacks ------------------------------------------------------------

def _in_plex(section, pin: dict):
    """The pinned album or artist as the library has it now, or None."""
    from plexapi.exceptions import NotFound
    same = lambda item: (item.type == pin['type'] and (
        (pin['guid'] and getattr(item, 'guid', '') == pin['guid'])
        or norm(item.title) == norm(pin['album'] or pin['artist'])))
    try:
        item = section._server.fetchItem(int(pin['key']))
        if same(item):
            return item
    except (NotFound, ValueError):
        pass
    if pin['type'] == 'album':
        found = [a for a in section.searchAlbums(title=pin['album']) if norm(a.parentTitle) == norm(pin['artist'])]
    else:
        found = section.searchArtists(title=pin['artist'])
    return next((item for item in found if same(item)), None)


def missing_of_album(section, pin: dict) -> dict:
    """{'songs', 'here', 'total', 'key', 'note'} of a pinned album."""
    album = _in_plex(section, pin)
    if album is None:
        return {'songs': [], 'here': 0, 'total': 0, 'note': 'not in the library any more'}
    present = [t.title for t in album.tracks()]
    release = album_tracks(album.parentTitle or pin['artist'], album.title, present, named=True)
    have = {song_identity(t) for t in present}
    songs = [{'artist': album.parentTitle or pin['artist'], 'title': t['title'], 'album': album.title,
              'deezer_track': t['deezer_track']} for t in release if song_identity(t['title']) not in have]
    return {'songs': songs, 'here': len(present), 'total': len(present) + len(songs), 'key': str(album.ratingKey),
            'note': '' if release else 'no release with these songs found'}


def missing_of_artist(section, pin: dict, lidarr=None, root_folder: str = '', now: Optional[float] = None) -> dict:
    """The same for a pinned artist. With `lidarr` (LidarrArtists) it is asked
    for everything on the first look, and gets its head start."""
    now = now or time.time()
    artist = _in_plex(section, pin)
    if artist is None:
        return {'songs': [], 'here': 0, 'total': 0, 'note': 'not in the library any more'}
    titles = [t.title for t in artist.tracks()]
    out = {'here': len(titles), 'key': str(artist.ratingKey), 'note': ''}
    deezer = deezer_artist(artist.title, titles)
    if lidarr is not None and 'lidarr' not in pin:
        found = lidarr.find(artist.title, titles, deezer)
        lidarr_id, searched = lidarr.want_everything(found, root_folder) if found else (None, 0)
        out['lidarr'] = lidarr_id
        out['lidarr_until'] = now + LIDARR_HEAD_START_HOURS * 3600 if searched else 0
        logger.info(f"📌 {artist.title}: " + (f"Lidarr searches for {searched} release(s)" if lidarr_id
                                              else "not for Lidarr; MusicAI gets the songs itself"))
    if not deezer:
        return dict(out, songs=[], total=len(titles), note='' if out.get('lidarr', pin.get('lidarr'))
                    else 'nobody with these songs found on Deezer')
    have = {song_identity(t) for t in titles}
    songs = catalogue(deezer, artist.title, ARTIST_SONGS)
    lacking = [s for s in songs if song_identity(s['title']) not in have]
    return dict(out, songs=lacking, total=len(titles) + len(lacking))


def _name(pin: dict) -> str:
    return pin.get('title') or pin['album'] or pin['artist']


def song_key(song: dict) -> str:
    return f"{norm(song.get('artist'))}|{norm(song.get('title'))}"


def _merge(pin: dict, found: dict, now: float) -> None:
    """The songs still missing join the ones known: a song that was downloaded
    or given up stays so, one that arrived by itself is no longer waited for."""
    known, fresh = pin.get('songs', {}), {song_key(s): s for s in found.pop('songs')}
    songs = {k: s for k, s in known.items() if s['status'] != 'waiting'}
    for key, song in fresh.items():
        if key not in songs:
            songs[key] = dict(song, status='waiting', tries=known.get(key, {}).get('tries', 0))
    pin.update(found, songs=songs, looked=now)


def sync(section, server: str, lidarr_for: Callable[[str], Optional[object]] = lambda user: None,
         root_folder: str = '', now: Optional[float] = None) -> Dict[str, int]:
    """Read everybody's pins and work out what they lack. `section` is the
    music library through the owner's connection, `server` its id."""
    now = now or time.time()
    result = {'new': 0, 'gone': 0}
    if _load('pins_access.json').get('_returned'):
        give_back()
    names = everyone()
    if not names:                                              # the user mapping can't be read
        logger.warning("📌 Nobody in the user mapping: the pins stay as they are")
        return result
    owner = names[0]                                           # settled once: the mapping may change meanwhile
    for user in names:
        try:
            access = access_of(user)
            items = read_list(*access, had_some=bool(load().get(user, {}).get('pins'))) if access else None
        except Exception as exc:
            logger.warning(f"Pins of one listener not read: {type(exc).__name__}")
            access, items = True, None
        with editing() as data:
            if user != owner and not may_read(user):           # never allowed, or taken back just now
                result['gone'] += bool(data.pop(user, None))
                continue
            if access is None:
                continue
            me = data.setdefault(user, {'pins': {}})
            me['readable'] = items is not None
            if items is None:
                continue
            me['read'], current = now, pinned_music(items, server)
            for pin_id in [i for i in me['pins'] if i not in current]:
                gone = me['pins'].pop(pin_id)
                result['gone'] += 1
                logger.info(f"📌 No longer pinned: {_name(gone)}")
            for pin_id, pin in current.items():
                if pin_id in me['pins']:
                    me['pins'][pin_id].update({k: v for k, v in pin.items() if k != 'key'})
                else:
                    me['pins'][pin_id] = pin
                    result['new'] += 1
                    logger.info(f"📌 Newly pinned {pin['type']}: {_name(pin)}")
    with editing() as data:                                    # somebody no longer in the mapping
        for user in [u for u in data if not u.startswith('_') and u not in names]:
            del data[user]
            result['gone'] += 1

    for user, me in load().items():
        for pin_id, pin in me['pins'].items():
            if pin['type'] == 'playlist':
                continue
            head_start_over = pin.get('looked', 0) < pin.get('lidarr_until', 0) <= now
            if 'looked' in pin and now - pin['looked'] < AGAIN_HOURS * 3600 and not head_start_over:
                continue
            try:
                found = (missing_of_album(section, pin) if pin['type'] == 'album'
                         else missing_of_artist(section, pin, lidarr_for(user), root_folder, now))
            except (Unavailable, requests.RequestException) as exc:
                logger.warning(f"📌 {_name(pin)}: looked at again later ({str(exc)[:120]})")
                continue
            with editing() as data:
                mine = data.get(user, {}).get('pins', {}).get(pin_id)
                if mine is not None:
                    _merge(mine, found, now)
                    waiting = sum(s['status'] == 'waiting' for s in mine['songs'].values())
                    logger.info(f"📌 {_name(pin)}: {mine['here']} song(s) here, {waiting} to get")
    return result


def keep_lidarr_to_pins(lidarr_for: Callable[[str], Optional[object]], changed: bool = False,
                        now: Optional[float] = None) -> None:
    """Lidarr monitors the pinned artists and no other: after a change, and
    every MONITORING_HOURS, as it adds artists by itself."""
    now = now or time.time()
    if not changed and now - _load('pins.json').get('_monitored', 0) < MONITORING_HOURS * 3600:
        return
    wanted: Dict[str, Tuple[object, Set[int]]] = {}
    known = load()
    for user in everyone():
        lidarr = lidarr_for(user)
        if lidarr is None:
            continue
        ids = wanted.setdefault(lidarr.url, (lidarr, set()))[1]
        ids |= {p['lidarr'] for p in known.get(user, {}).get('pins', {}).values() if p.get('lidarr')}
    try:
        for lidarr, ids in wanted.values():
            lidarr.keep_only(ids)
    except requests.RequestException as exc:
        logger.warning(f"[LIDARR] Monitoring not checked: {type(exc).__name__}")
        return
    with editing() as data:
        data['_monitored'] = now


# -- downloading -----------------------------------------------------------------------

def room_left(folder: str) -> bool:
    """Whether the disk has room for more."""
    try:
        return shutil.disk_usage(folder).free / 1024 ** 3 >= MIN_FREE_GB
    except OSError:
        return False


def next_song(now: Optional[float] = None, skip: Iterable[tuple] = ()) -> Optional[Tuple[str, str, str, dict]]:
    """(Plex user, pin id, song key, song) to download next: pinned albums
    before pinned artists, the pin with the fewest downloads first, so one
    long catalogue doesn't hold up the others."""
    now, skip = now or time.time(), set(skip)
    best = None
    for user, me in load().items():
        for pin_id, pin in me['pins'].items():
            if pin.get('lidarr_until', 0) > now:
                continue
            songs = pin.get('songs', {})
            key = next((k for k, s in songs.items() if s['status'] == 'waiting' and (user, pin_id, k) not in skip), None)
            if key is None:
                continue
            rank = (pin['type'] != 'album', sum(s['status'] == 'done' for s in songs.values()), pin.get('pinned', 0))
            if best is None or rank < best[0]:
                best = (rank, (user, pin_id, key, songs[key]))
    return best[1] if best else None


def settled(user: str, pin_id: str, key: str, ok: bool) -> None:
    """A download ended: done, or tried once more."""
    with editing() as data:
        song = data.get(user, {}).get('pins', {}).get(pin_id, {}).get('songs', {}).get(key)
        if song is None:
            return
        song['tries'] = song.get('tries', 0) + (not ok)
        song['status'] = 'done' if ok else 'failed' if song['tries'] >= MAX_TRIES else 'waiting'


# -- what a pin means elsewhere --------------------------------------------------------

def references(user: Optional[str] = None) -> Tuple[Set[str], Set[str]]:
    """Plex keys of the pinned (albums, artists), of one listener or of all."""
    out: Dict[str, Set[str]] = {kind: set() for kind in KINDS}
    for name, me in load().items():
        if user is None or name.casefold() == user.casefold():
            for pin in me['pins'].values():
                out[pin['type']].add(pin['key'])
    return out['album'], out['artist']


def kept_by() -> Callable[[object], bool]:
    """Whether a Plex track belongs to something pinned."""
    albums, artists = references()
    songs = {key for me in load().values() for pin in me['pins'].values() for key in pin.get('kept', [])}
    return lambda track: (str(getattr(track, 'parentRatingKey', '')) in albums
                          or str(getattr(track, 'grandparentRatingKey', '')) in artists
                          or str(getattr(track, 'ratingKey', '')) in songs)


def summary(user: str, now: Optional[float] = None) -> List[dict]:
    """The listener's pins: {'type', 'name', 'here', 'to_get', 'got', 'failed', 'note', 'lidarr'},
    and of a playlist {'type', 'name', 'looked', 'note', 'home', 'grown', 'last'}."""
    now, out = now or time.time(), []
    for pin in sorted(load().get(user, {}).get('pins', {}).values(), key=lambda p: (p['type'], -p.get('pinned', 0))):
        if pin['type'] == 'playlist':
            grown = pin.get('grown', [])
            out.append({'type': 'playlist', 'name': _name(pin), 'looked': 'looked' in pin, 'note': pin.get('note', ''),
                        'home': pin.get('home') if pin.get('separate') else '', 'grown': len(grown),
                        'last': f"{grown[-1]['artist']} – {grown[-1]['title']}" if grown else ''})
            continue
        states = [s['status'] for s in pin.get('songs', {}).values()]
        out.append({'type': pin['type'], 'name': f"{pin['album']} — {pin['artist']}" if pin['album'] else pin['artist'],
                    'looked': bool(pin.get('looked')), 'here': pin.get('here', 0), 'to_get': states.count('waiting'),
                    'got': states.count('done'), 'failed': states.count('failed'), 'note': pin.get('note', ''),
                    'lidarr': pin.get('lidarr_until', 0) > now})
    return out
