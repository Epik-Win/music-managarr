"""A few words on every playlist MusicAI makes, in its description in Plex
and Plexamp: what it is, where its songs come from and how long they stay.

Each description starts with MARK, so MusicAI can tell its own from one the
playlist's owner wrote: only an empty description or one of MusicAI's is
written. A playlist gets its description when it is made, and once a day
every user's playlists are looked over (describe_all), so playlists made
before and renamed settings are covered too.
"""
import logging
import os
from typing import Dict, Optional
from urllib.parse import urlparse

logger = logging.getLogger('musicai.playlist_info')

MARK = 'MusicAI · '
# Picked for You's description without the mark is MusicAI's too.
_UNMARKED_OWN = ("Songs here you haven't heard yet",)


def _names() -> Dict[str, str]:
    """{playlist title: kind} of the playlists with a fixed name."""
    import delete_playlist
    import taste
    return {
        os.environ.get('TRENDING_PLAYLIST_NAME', 'Trending Now for You'): 'trending',
        os.environ.get('SIMILAR_PLAYLIST_NAME', 'You Might Like'): 'similar',
        taste.for_you_playlist_name(): 'for_you',
        'Soon to go': 'soon_to_go',
        'Fix Metadata': 'fix_metadata',
        'Manual Fix': 'manual_fix',
        delete_playlist.playlist_name(): 'delete',
    }


TEXTS = {
    'trending': "New songs for you from the charts and popular playlists. "
                "Each one stays here until you have listened to it.",
    'similar': "New songs picked for your taste: like the ones you love, "
               "missing songs of albums you like. Each one stays here until you have listened to it.",
    'for_you': "Songs already in the library that you haven't heard yet and that sound like the ones you love. "
               "Each one stays until you listen to it; new picks take the free places every day.",
    'soon_to_go': "Songs the listeners here didn't take to: the first to leave when space runs out. "
                  "Rate one 4★ or 5★ to keep it.",
    'fix_metadata': "Add a song whose title, artist, album or cover is wrong. It is corrected and taken off "
                    "this playlist, usually within a day.",
    'manual_fix': "Songs MusicAI couldn't correct by itself. Each one leaves this playlist once it is fixed.",
    'delete': "Songs added here are deleted from the library, for everyone, once a day.",
}


def _source(url: str) -> str:
    host = (urlparse(url or '').hostname or '').lower()
    for name in ('Spotify', 'YouTube', 'Deezer', 'SoundCloud', 'TikTok'):
        if name.lower() in host or (name == 'YouTube' and host.endswith('youtu.be')):
            return name
    return ''


def text_for(title: str, copied_from: str = '') -> Optional[str]:
    """The description of a playlist MusicAI makes, by its title (and, for a
    copied playlist, the link it came from); None for anybody else's."""
    import ai_playlist
    kind = _names().get(title)
    if kind:
        return TEXTS[kind]
    if title.startswith(ai_playlist.PREFIX) and len(title) > len(ai_playlist.PREFIX):
        words = title[len(ai_playlist.PREFIX):].strip()
        return (f'Made by the AI from the words "{words}", with songs already in the library. '
                f'Type /ai_playlist with the same words again for a fresh version.')
    import pinned_playlists
    more = pinned_playlists.text_for(title)
    if more:
        return more
    if copied_from:
        source = _source(copied_from)
        return (f"A copy of the {source + ' ' if source else ''}playlist you sent on Discord, "
                f"in its order. Its songs were downloaded into the library.")
    return None


def _mine(summary: str) -> bool:
    return not summary or summary.startswith(MARK) or summary.startswith(_UNMARKED_OWN)


def describe(playlist, text: Optional[str] = None) -> bool:
    """Write the playlist's description (`text`, else the one for its title)
    unless its owner wrote their own. Returns whether it was written."""
    text = text if text is not None else text_for(getattr(playlist, 'title', '') or '')
    if not text:
        return False
    wanted = MARK + text
    now = str(getattr(playlist, 'summary', '') or '')
    if now == wanted or not _mine(now):
        return False
    try:
        playlist.editSummary(wanted)
        return True
    except Exception as exc:
        logger.debug(f"Could not describe '{getattr(playlist, 'title', '')}': {exc}")
        return False


def copied_playlists(user: str, data_dir: Optional[str] = None) -> Dict[str, str]:
    """{playlist title: link} of the playlists the user had copied over Discord."""
    import request_history
    path = os.path.join(data_dir or os.environ.get('DATA_DIR', '/app/data'), 'discord_requests.json')
    try:
        history = request_history.load(path)
    except Exception as exc:
        logger.debug(f"Request history not read: {exc}")
        return {}
    out: Dict[str, str] = {}
    for name, entries in history.items():
        if name.casefold() != (user or '').casefold():
            continue
        for e in entries or []:
            if isinstance(e, dict) and e.get('playlist') and e.get('url'):
                out.setdefault(str(e['playlist']), str(e['url']))
    return out


def describe_all(server, user: str) -> int:
    """Describe every playlist MusicAI made on the user's account. Returns how
    many descriptions were written."""
    copied = copied_playlists(user)
    written = 0
    for playlist in server.playlists():
        if getattr(playlist, 'playlistType', 'audio') != 'audio' or getattr(playlist, 'smart', False):
            continue
        title = getattr(playlist, 'title', '') or ''
        written += describe(playlist, text_for(title, copied.get(title, '')))
    return written
