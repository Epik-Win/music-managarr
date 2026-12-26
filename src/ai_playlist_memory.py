"""What became of the AI playlists MusicAI made: kept, or deleted by their owner.

Each AI playlist is noted when it is saved on a listener's account (`remember`):
its title, the words it was asked with, its songs and artists. Once a day the
metadata daemon looks at every listener's playlists (`notice_deleted`): a noted
playlist that is gone, and that MusicAI didn't replace or delete itself, was
deleted by its owner. That says the playlist as a whole didn't suit them:

- its songs count against the listener's taste (taste.liking), unless they
  rated a song well or kept playing it, and so do its artists, through them;
- their next AI playlists leave those songs out, and the AI is told which
  playlists they deleted (`deleted_requests`).

Kept in DATA_DIR/ai_playlists.json, by Plex user.
"""
import fcntl
import json
import logging
import os
import time
from contextlib import contextmanager
from typing import Dict, Iterable, List, Set, Tuple

logger = logging.getLogger('musicai.ai_playlist_memory')

KEEP_DELETED = 20          # the deleted playlists remembered per listener, newest first


def _path() -> str:
    return os.path.join(os.environ.get('DATA_DIR', '/app/data'), 'ai_playlists.json')


@contextmanager
def _editing():
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path, encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        data.setdefault('made', {})
        data.setdefault('deleted', {})
        yield data
        with open(path + '.tmp', 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(path + '.tmp', path)


def _read() -> Dict[str, dict]:
    try:
        with open(_path(), encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    return {'made': data.get('made') or {}, 'deleted': data.get('deleted') or {}}


def _user(name: str) -> str:
    return (name or '').casefold()


def _artist(track) -> str:
    return (getattr(track, 'grandparentTitle', None) or getattr(track, 'originalTitle', None) or '').strip()


def remember(user: str, title: str, words: str, tracks: Iterable[object]) -> None:
    """An AI playlist saved on the user's account (replacing one of the same title)."""
    tracks = list(tracks)
    artists = [a for a, _n in sorted(_counts(_artist(t) for t in tracks).items(), key=lambda x: -x[1]) if a]
    with _editing() as data:
        data['made'].setdefault(_user(user), {})[title] = {
            'words': words, 'keys': [str(getattr(t, 'ratingKey', '')) for t in tracks],
            'artists': artists[:8], 'made': time.time()}


def _counts(values: Iterable[str]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out


def forget(title: str, users: Iterable[str] = ()) -> None:
    """MusicAI deleted the playlist itself (the Delete button of one made for
    everyone): its owners didn't, so it says nothing of their taste."""
    with _editing() as data:
        for user in [_user(u) for u in users] or list(data['made']):
            data['made'].get(user, {}).pop(title, None)


def notice_deleted(user: str, server) -> List[str]:
    """The user's noted AI playlists that are gone from their account: deleted
    by them. Returns their titles."""
    have = {getattr(p, 'title', '') for p in server.playlists()}
    gone = []
    with _editing() as data:
        made = data['made'].get(_user(user), {})
        for title in [t for t in made if t not in have]:
            entry = dict(made.pop(title), title=title, deleted=time.time())
            data['deleted'].setdefault(_user(user), []).insert(0, entry)
            gone.append(title)
        data['deleted'][_user(user)] = data['deleted'].get(_user(user), [])[:KEEP_DELETED]
    return gone


def deleted(user: str) -> List[dict]:
    """The user's deleted AI playlists, newest first."""
    return list(_read()['deleted'].get(_user(user), []))


def dismissed_songs(user: str) -> Set[str]:
    """Plex keys of the songs of the AI playlists the user deleted."""
    return {k for entry in deleted(user) for k in entry.get('keys') or [] if k}


def deleted_requests(user: str, limit: int = 5) -> List[Tuple[str, List[str]]]:
    """(words, main artists) of the user's latest deleted AI playlists."""
    return [(e.get('words') or e.get('title', ''), list(e.get('artists') or [])) for e in deleted(user)[:limit]]
