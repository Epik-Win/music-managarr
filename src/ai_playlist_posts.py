"""The AI playlists made for everyone, as posted in the requests channel.

`/ai_playlist` used in the requests channel posts its result there for
everyone to see, and it stays: the channel's tidying leaves these posts
alone. Each post is written down in `DATA_DIR/ai_playlist_posts.json`:

    {"<message id>": {"title": "AI: …", "channel_id": …, "creator_id": …,
                      "creator": "<Discord name>", "owners": ["<Plex user>", …],
                      "created": "<iso>"}}

Only its creator or the admin can delete one (its Delete button). Deleting it,
or its message being deleted in Discord, deletes the playlist from every
owner's Plex account; once no owner has it in Plex any more, the post goes.
"""
import json
import os
from datetime import datetime
from typing import Dict, Iterable, List, Optional


def path() -> str:
    return os.path.join(os.environ.get('DATA_DIR', '/app/data'), 'ai_playlist_posts.json')


def load() -> Dict[str, dict]:
    try:
        with open(path()) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(posts: Dict[str, dict]) -> None:
    os.makedirs(os.path.dirname(path()), exist_ok=True)
    tmp = path() + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(posts, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path())


def add(message_id: int, title: str, channel_id: int, creator_id: int, creator: str,
        owners: Iterable[str]) -> dict:
    posts = load()
    record = {'title': title, 'channel_id': int(channel_id), 'creator_id': int(creator_id), 'creator': creator,
              'owners': list(owners), 'created': datetime.now().isoformat(timespec='seconds')}
    posts[str(message_id)] = record
    _save(posts)
    return record


def get(message_id: int) -> Optional[dict]:
    return load().get(str(message_id))


def remove(message_id: int) -> Optional[dict]:
    """Forget a post; returns its record, or None when it wasn't one."""
    posts = load()
    record = posts.pop(str(message_id), None)
    if record is not None:
        _save(posts)
    return record


def same_title(title: str, channel_id: int) -> List[int]:
    """The posts of a playlist of this title in this channel (asking again
    with the same words replaces it)."""
    return [int(mid) for mid, r in load().items() if r.get('title') == title and r.get('channel_id') == int(channel_id)]


def message_ids() -> set:
    return {int(mid) for mid in load()}


def may_delete(record: dict, user_id: int, is_admin: bool) -> bool:
    """Only the playlist's creator or the admin may delete it."""
    return is_admin or int(record.get('creator_id') or 0) == int(user_id)


def delete_copies(servers: Dict[str, object], title: str) -> List[str]:
    """Delete the playlist of this title from each owner's account
    ({Plex user: their own connection, None when it can't be had}).
    Returns the owners whose copy is gone (deleted now or already)."""
    gone = []
    for owner, server in servers.items():
        if server is None:
            continue
        try:
            for playlist in server.playlists():
                if playlist.title == title:
                    playlist.delete()
            gone.append(owner)
        except Exception:
            continue
    return gone


def anyone_has(servers: Dict[str, object], title: str) -> Optional[bool]:
    """Whether any owner still has the playlist in Plex; None when no owner's
    account could be read (then nothing is concluded)."""
    read = False
    for server in servers.values():
        if server is None:
            continue
        try:
            if any(p.title == title for p in server.playlists()):
                return True
            read = True
        except Exception:
            continue
    return False if read else None
