""""Are You Sure?": songs a listener rated one way and listens to another.

Stars are what a listener says; their listening is what they do. When the two
disagree for a long time, about many songs, the stars may not be true any
more. This is meant to be rare: only a listener whose stars and listening
disagree again and again, about several songs, ever gets the playlist.

A song is doubtful (`doubts`) when, since its rating was last given (Plex's
lastRatedAt; re-rating a song starts it over):

- it has at least MIN_PLAYS tracked plays (listening.py), on at least MIN_DAYS
  different days, and
- at least SHARE of them contradict the rating: left in its first seconds
  (skipped) for a song rated 4★ or 5★, heard to the end for one rated 1★ or 2★.

3★ songs say nothing either way. Once a day (the metadata daemon) a listener
with at least MIN_SONGS doubtful songs gets a playlist of them on their own
account, PLAYLIST, whose description says why each one is there. A song
leaves it once it is no longer doubtful (re-rated, or listened to as its
stars say); the playlist goes once it is empty, and is made again only when
MIN_SONGS songs are doubtful again.
"""
import logging
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger('musicai.are_you_sure')


def _env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


MIN_PLAYS = int(_env('ARE_YOU_SURE_MIN_PLAYS', 8))
MIN_DAYS = int(_env('ARE_YOU_SURE_MIN_DAYS', 3))
SHARE = _env('ARE_YOU_SURE_SHARE', 0.8)
MIN_SONGS = int(_env('ARE_YOU_SURE_MIN_SONGS', 3))
LOVED_RATING, DISLIKED_RATING = 8, 4          # Plex's 0–10: 4★ and up, 2★ and down


def playlist_name() -> str:
    return os.environ.get('ARE_YOU_SURE_PLAYLIST_NAME', '').strip() or 'Are You Sure?'


def enabled() -> bool:
    return os.environ.get('ENABLE_ARE_YOU_SURE', 'true').strip().lower() not in ('0', 'false', 'no', 'off')


@dataclass
class Doubt:
    track: object
    stars: float
    plays: int
    against: int            # plays that contradict the stars

    @property
    def why(self) -> str:
        what = 'skipped' if self.stars >= LOVED_RATING / 2 else 'played to the end'
        return (f"{_artist(self.track)} — {getattr(self.track, 'title', '')}: rated {self.stars:g}★, "
                f"{what} {self.against} of {self.plays} times since")


def _artist(track) -> str:
    return (getattr(track, 'originalTitle', None) or getattr(track, 'grandparentTitle', None) or '').strip()


def _rated_at(track) -> float:
    when = getattr(track, 'lastRatedAt', None)
    if isinstance(when, datetime):
        return when.timestamp()
    try:
        return float(when or 0)
    except (TypeError, ValueError):
        return 0.0


def doubts(rated: Iterable[object], listens: Iterable[Tuple[str, str, str, str, float]]) -> List[Doubt]:
    """The rated songs (Plex tracks with userRating and lastRatedAt) whose
    tracked plays since their rating contradict it. `listens` are the
    listener's (Plex key, artist, title, outcome, when); a play of a song Plex
    has since re-added under a new key is found by its artist and title."""
    from taste import song_key
    by_key: Dict[str, list] = defaultdict(list)
    by_name: Dict[tuple, list] = defaultdict(list)
    for key, artist, title, outcome, when in listens:
        play = (outcome, float(when or 0))
        by_key[str(key)].append(play)
        by_name[song_key(artist or '', title or '')].append(play)
    found = []
    for track in rated:
        rating = getattr(track, 'userRating', None) or 0
        if DISLIKED_RATING < rating < LOVED_RATING:
            continue
        plays = by_key.get(str(getattr(track, 'ratingKey', ''))) \
            or by_name.get(song_key(_artist(track), getattr(track, 'title', '') or '')) or []
        since = _rated_at(track)
        plays = [p for p in plays if p[1] >= since]
        days = {datetime.fromtimestamp(when).date() for _o, when in plays}
        if len(plays) < MIN_PLAYS or len(days) < MIN_DAYS:
            continue
        against = sum(1 for outcome, _w in plays if outcome == ('skipped' if rating >= LOVED_RATING else 'finished'))
        if against >= SHARE * len(plays):
            found.append(Doubt(track, rating / 2, len(plays), against))
    return found


def _listens(accounts: Iterable[int], user: str, path: Optional[str] = None) -> List[tuple]:
    import listening
    accounts = sorted({int(a) for a in accounts})
    if not os.path.exists(path or listening.db_path()):
        return []
    conn = listening.connect(path)
    marks = ','.join('?' * len(accounts)) or 'NULL'
    try:
        return conn.execute(f'SELECT track_key, artist, title, outcome, started FROM listens '
                            f'WHERE account IN ({marks}) OR (account = 0 AND lower(user) = ?)',
                            (*accounts, (user or '').casefold())).fetchall()
    finally:
        conn.close()


def describe(found: List[Doubt]) -> str:
    lines = [d.why for d in found[:12]]
    more = f"\n…and {len(found) - len(lines)} more." if len(found) > len(lines) else ''
    return ("Your stars and your listening disagree about these songs: rated 4★ or more but skipped "
            "almost every time, or rated 1★ or 2★ but heard to the end again and again. Are you sure? "
            "Re-rate the ones your stars no longer fit; a song leaves once you do.\n\n"
            + '\n'.join(lines) + more)


def refresh(admin_server, server, user: str, is_admin: bool, section_name: str) -> int:
    """The listener's "Are You Sure?" playlist, from their ratings and their
    tracked listening. Returns the number of songs in it."""
    import playlist_info
    import taste
    name = playlist_name()
    rated = server.library.section(section_name).search(libtype='track', filters={'userRating>>': 0})
    found = doubts(rated, _listens(taste.account_ids(admin_server, user, is_admin), user))
    existing = [p for p in server.playlists() if getattr(p, 'title', '') == name
                and getattr(p, 'playlistType', 'audio') == 'audio' and not getattr(p, 'smart', False)]
    if not found or (not existing and len(found) < MIN_SONGS):
        for playlist in existing:
            playlist.delete()
            logger.info(f"🤔 {user}: '{name}' removed, nothing doubtful left")
        return 0
    if existing:
        playlist = existing[0]
        wanted = {str(d.track.ratingKey) for d in found}
        items = playlist.items()
        have = {str(i.ratingKey) for i in items}
        new = [d.track for d in found if str(d.track.ratingKey) not in have]
        if new:
            playlist.addItems(new)
        gone = [i for i in items if str(i.ratingKey) not in wanted]
        if gone:
            playlist.removeItems(gone)
    else:
        playlist = server.createPlaylist(name, items=[d.track for d in found])
    playlist_info.describe(playlist, describe(found))
    logger.info(f"🤔 {user}: '{name}' holds {len(found)} song(s) their stars and listening disagree on")
    return len(found)
