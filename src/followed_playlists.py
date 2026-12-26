"""Spotify playlists a listener follows: every song in them is downloaded,
now and whenever the playlist gets new ones, and counts as liked.

A listener follows a public Spotify playlist with `/follow_playlist` in
Discord and stops with `/unfollow_playlist`. No Plex playlist is made: the
songs simply join the library. Each song a followed playlist brings is taken
as one the listener rated 4★ (taste.liking, `files_of`): they chose the
playlist. Like a request, it is never on probation.

Kept in DATA_DIR/followed_playlists.json, by Discord user id: the listener's
Plex name, their private requests thread, the message listing what they
follow at the bottom of that thread, and per playlist its link, name and
songs, each 'waiting' until it is downloaded ('done', with its file) or given
up after MAX_TRIES ('failed'). The Discord bot checks every playlist again
every CHECK_HOURS and downloads what is waiting (discord_bot.follow_playlists).
"""
import fcntl
import json
import logging
import os
import re
import time
from contextlib import contextmanager
from typing import Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger('musicai.followed_playlists')

CHECK_HOURS = float(os.environ.get('FOLLOW_PLAYLIST_CHECK_HOURS', '12') or 12)
MAX_TRIES = 5
_ID = re.compile(r'(?:open\.spotify\.com/(?:intl-[\w-]+/)?playlist/|spotify:playlist:)([A-Za-z0-9]{10,})')


def playlist_id(link: str) -> Optional[str]:
    """The Spotify playlist id in a link, or None for anything else."""
    found = _ID.search(link or '')
    return found.group(1) if found else None


def _path() -> str:
    return os.path.join(os.environ.get('DATA_DIR', '/app/data'), 'followed_playlists.json')


@contextmanager
def editing():
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path, encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        yield data
        with open(path + '.tmp', 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(path + '.tmp', path)


def load() -> Dict[str, dict]:
    try:
        with open(_path(), encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def song_key(track: dict) -> str:
    from lidarr_catalog import compact
    return f"{compact(track.get('artist') or '')}|{compact(track.get('title') or '')}"


def _add_songs(playlist: dict, tracks: Iterable[dict]) -> int:
    songs = playlist.setdefault('songs', {})
    new = 0
    for track in tracks:
        if not track.get('artist') or not track.get('title'):
            continue
        key = song_key(track)
        if key not in songs:
            songs[key] = {'artist': track['artist'], 'title': track['title'], 'album': track.get('album') or '',
                          'status': 'waiting', 'tries': 0}
            new += 1
    return new


def follow(user_id, plex_user: str, thread_id: Optional[int], link: str, name: str,
           tracks: Iterable[dict]) -> Tuple[bool, int]:
    """Follow the playlist. Returns (already followed, songs it brings)."""
    pid = playlist_id(link)
    with editing() as data:
        me = data.setdefault(str(user_id), {'playlists': {}})
        me['plex_user'], me['thread_id'] = plex_user, thread_id or me.get('thread_id')
        if pid in me['playlists']:
            return True, 0
        playlist = me['playlists'][pid] = {'url': f'https://open.spotify.com/playlist/{pid}', 'name': name,
                                           'added': time.time(), 'checked': time.time(), 'songs': {}}
        return False, _add_songs(playlist, tracks)


def unfollow(user_id, pid: str) -> Optional[str]:
    """Stop following; the playlist's name, or None when it wasn't followed.
    Its songs stay in the library."""
    with editing() as data:
        playlist = (data.get(str(user_id)) or {}).get('playlists', {}).pop(pid, None)
    return playlist.get('name') if playlist else None


def refreshed(user_id, pid: str, name: Optional[str], tracks: Optional[Iterable[dict]]) -> int:
    """The playlist as Spotify shows it now (None: it can't be read now).
    Returns the songs it brought that weren't there before."""
    with editing() as data:
        playlist = (data.get(str(user_id)) or {}).get('playlists', {}).get(pid)
        if playlist is None:
            return 0
        playlist['checked'] = time.time()
        playlist['readable'] = tracks is not None
        if tracks is None:
            return 0
        playlist['name'] = name or playlist['name']
        return _add_songs(playlist, tracks)


def due(now: Optional[float] = None) -> List[Tuple[str, str, str]]:
    """(user id, playlist id, link) of the playlists to read again."""
    now = now or time.time()
    return [(uid, pid, p['url']) for uid, me in load().items() for pid, p in me.get('playlists', {}).items()
            if now - p.get('checked', 0) >= CHECK_HOURS * 3600]


def waiting() -> List[Tuple[str, str, str, str, dict]]:
    """(user id, Plex user, playlist id, song key, song) of every song still to download."""
    return [(uid, me.get('plex_user', ''), pid, key, song) for uid, me in load().items()
            for pid, p in me.get('playlists', {}).items() for key, song in p.get('songs', {}).items()
            if song.get('status') == 'waiting']


def settled(user_id, pid: str, key: str, ok: bool, file: str = '') -> None:
    """A download ended: done (with its file), or tried once more."""
    with editing() as data:
        song = (data.get(str(user_id)) or {}).get('playlists', {}).get(pid, {}).get('songs', {}).get(key)
        if song is None:
            return
        if ok:
            song.update(status='done', file=file or song.get('file', ''))
        else:
            song['tries'] = song.get('tries', 0) + 1
            if song['tries'] >= MAX_TRIES:
                song['status'] = 'failed'


def summary(user_id) -> List[dict]:
    """What the listener follows: {'id', 'name', 'url', 'done', 'waiting', 'failed', 'readable'} each."""
    out = []
    for pid, p in (load().get(str(user_id)) or {}).get('playlists', {}).items():
        counts = {'done': 0, 'waiting': 0, 'failed': 0}
        for song in p.get('songs', {}).values():
            counts[song.get('status', 'waiting')] = counts.get(song.get('status', 'waiting'), 0) + 1
        out.append({'id': pid, 'name': p.get('name') or pid, 'url': p['url'], 'readable': p.get('readable', True),
                    **counts})
    return sorted(out, key=lambda p: p['name'].casefold())


def files_of(plex_user: str) -> Set[str]:
    """Files of the songs the user's followed playlists brought."""
    return {os.path.normpath(song['file']) for me in load().values()
            if (me.get('plex_user') or '').casefold() == (plex_user or '').casefold()
            for p in me.get('playlists', {}).values() for song in p.get('songs', {}).values()
            if song.get('status') == 'done' and song.get('file')}


def notice_of(user_id) -> Tuple[Optional[int], Optional[int]]:
    me = load().get(str(user_id)) or {}
    return me.get('thread_id'), me.get('notice_id')


def remember_notice(user_id, message_id: Optional[int]) -> None:
    with editing() as data:
        if str(user_id) in data:
            data[str(user_id)]['notice_id'] = message_id
