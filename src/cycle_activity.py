"""The nightly check: is a download cycle worth running for a listener tonight?

Once a night, at the quietest hour of the day, the manager looks at what each
listener played and runs a download cycle only for those it is worth it for.
A cycle is worth it when all three hold:

1. **Busy lately**: in the last CYCLE_RECENT_DAYS (3) days they played at
   least one song, and at least as many as they usually play in that many
   days (their average over the CYCLE_USUAL_DAYS (56) days before).
2. **Something new to learn from**: at least CYCLE_MIN_PLAYS (40) plays since
   their last cycle. Every play counts, heard through, in part or skipped:
   each one tells something about what they like, and the cycle starts by
   reading their taste again from all of it.
3. **The last batch had its chance**: at least CYCLE_MIN_DAYS (7) days since
   their last cycle, so the songs it brought can be heard and judged first.

So someone who listens a lot gets new music about once a week, someone who
listens little gets it after the days they do listen, and someone who stopped
listening gets none until they start again.

Plays are counted from two places: the listening tracker (listening.py, every
play, skipped or not, while MusicAI runs) and Plex's history (finished plays,
also those made while MusicAI was down). A Plex play of the same song within
CYCLE_SAME_PLAY_SECONDS of a tracked one is that same play, counted once.

**The quietest hour** is the start of the CYCLE_QUIET_HOURS (3) hours in which
every listener together played least over the last CYCLE_USUAL_DAYS days, so
the night's cycles (downloads, Plex scans, retagging) run while nobody
listens. CYCLE_HOUR (0-23) fixes the hour instead; with fewer than
QUIET_MIN_PLAYS plays to go by, the check runs at DEFAULT_HOUR.
"""
import logging
import os
import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

logger = logging.getLogger('musicai.app')

DAY = 86400.0
DEFAULT_HOUR = 4
QUIET_MIN_PLAYS = 30


def _env_int(name: str, default: int, low: int = 0, high: Optional[int] = None) -> int:
    try:
        value = int(str(os.environ.get(name, default)).strip())
    except ValueError:
        return default
    value = max(low, value)
    return min(high, value) if high is not None else value


def min_days() -> int:
    return _env_int('CYCLE_MIN_DAYS', 7)


def min_plays() -> int:
    return _env_int('CYCLE_MIN_PLAYS', 40)


def recent_days() -> int:
    return _env_int('CYCLE_RECENT_DAYS', 3, low=1)


def usual_days() -> int:
    return _env_int('CYCLE_USUAL_DAYS', 56, low=7)


def quiet_hours() -> int:
    return _env_int('CYCLE_QUIET_HOURS', 3, low=1, high=12)


def fixed_hour() -> Optional[int]:
    raw = os.environ.get('CYCLE_HOUR', '').strip()
    if not raw:
        return None
    try:
        hour = int(raw)
    except ValueError:
        logger.warning(f"CYCLE_HOUR={raw!r} is not an hour (0-23); the quietest hour is used")
        return None
    return hour if 0 <= hour <= 23 else None


def same_play_seconds() -> int:
    return _env_int('CYCLE_SAME_PLAY_SECONDS', 900)


# -- the decision -------------------------------------------------------------------

@dataclass
class Decision:
    run: bool
    reason: str
    plays_since: int        # plays since their last cycle
    recent: int             # plays in the last recent_days()
    usual: float            # what they usually play in that many days
    days_since: Optional[float]

    def as_dict(self) -> Dict:
        return {'run': self.run, 'reason': self.reason, 'plays_since': self.plays_since,
                'recent': self.recent, 'usual': round(self.usual, 1),
                'days_since': None if self.days_since is None else round(self.days_since, 1)}


def _count(times: Sequence[float], start: float, end: float) -> int:
    """Plays in (start, end] of sorted epoch times."""
    return bisect_right(times, end) - bisect_right(times, start)


def decide(times: Iterable[float], last_cycle: Optional[float], now: float) -> Decision:
    """Whether a cycle is worth running at `now` for a listener whose plays
    happened at `times` (epoch seconds) and whose last cycle ended at
    `last_cycle` (None: never)."""
    times = sorted(t for t in times if t <= now)
    r, u = recent_days(), usual_days()
    recent = _count(times, now - r * DAY, now)
    usual = _count(times, now - (r + u) * DAY, now - r * DAY) / u * r
    plays_since = _count(times, last_cycle if last_cycle is not None else float('-inf'), now)
    days_since = None if last_cycle is None else (now - last_cycle) / DAY

    def result(run: bool, reason: str) -> Decision:
        return Decision(run, reason, plays_since, recent, usual, days_since)

    if days_since is not None and days_since < min_days():
        return result(False, f"last cycle {days_since:.0f} day(s) ago; cycles are at least {min_days()} days apart")
    if recent == 0:
        return result(False, f"no plays in the last {r} days")
    if recent < usual:
        return result(False, f"quieter than usual: {recent} plays in the last {r} days, usually {usual:.0f}")
    if plays_since < min_plays():
        return result(False, f"{plays_since} of {min_plays()} plays since the last cycle")
    since = "since the last cycle" if last_cycle is not None else "so far"
    return result(True, f"busy lately ({recent} plays in the last {r} days, usually {usual:.0f}); "
                        f"{plays_since} plays {since}")


# -- the quietest hour ---------------------------------------------------------------

def quiet_hour(times: Iterable[float], now: float) -> Tuple[int, str]:
    """(hour, why): the hour the nightly check runs at."""
    hour = fixed_hour()
    if hour is not None:
        return hour, "set by CYCLE_HOUR"
    since = now - usual_days() * DAY
    by_hour = Counter(datetime.fromtimestamp(t).hour for t in times if since < t <= now)
    total = sum(by_hour.values())
    if total < QUIET_MIN_PLAYS:
        return DEFAULT_HOUR, f"only {total} plays to go by"
    span = quiet_hours()
    load = {start: sum(by_hour.get((start + i) % 24, 0) for i in range(span)) for start in range(24)}
    least = min(load.values())
    # Of equally quiet starts, the first from DEFAULT_HOUR on.
    hour = min((h for h in range(24) if load[h] == least), key=lambda h: (h - DEFAULT_HOUR) % 24)
    return hour, f"{least} of {total} plays fell in {hour:02d}:00-{(hour + span) % 24:02d}:00 over {usual_days()} days"


def next_check(now: datetime, hour: int) -> datetime:
    """The next `hour`:00 local time strictly after `now` (a local datetime)."""
    at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return at if at > now else at + timedelta(days=1)


# -- where the plays come from -----------------------------------------------------------

def tracked_plays(db_path: str, since: float) -> List[Tuple[int, str, str, float]]:
    """(account, Plex name, Plex key, epoch) of every tracked play since `since`."""
    if not os.path.exists(db_path):
        return []
    try:
        conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=10)
        try:
            rows = conn.execute('SELECT account, user, track_key, started FROM listens WHERE started > ?',
                                (since,)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(f"Could not read the tracked plays: {exc}")
        return []
    return [(int(a or 0), str(u or ''), str(k or ''), float(t or 0)) for a, u, k, t in rows]


def history_plays(admin_server, since: float) -> List[Tuple[int, str, float]]:
    """(account, Plex key, epoch) of every finished song play in Plex's history
    since `since`, all music libraries. Only the server owner can read it."""
    out = []
    for h in admin_server.history(maxresults=500000, mindate=datetime.fromtimestamp(since)):
        if getattr(h, 'type', None) != 'track' or getattr(h, 'viewedAt', None) is None:
            continue
        out.append((int(getattr(h, 'accountID', 0) or 0), str(getattr(h, 'ratingKey', '') or ''),
                    h.viewedAt.timestamp()))
    return out


def listener_times(accounts: Set[int], names: Iterable[str],
                   tracked: Sequence[Tuple[int, str, str, float]],
                   history: Sequence[Tuple[int, str, float]]) -> List[float]:
    """One listener's plays (epoch, sorted): their tracked plays (by account,
    or by Plex name for plays the tracker got no account for), and the Plex
    plays no tracked play of the same song stands for."""
    names = {n.casefold() for n in names if n}
    mine = [(k, t) for a, u, k, t in tracked if a in accounts or (a == 0 and u.casefold() in names)]
    near: Dict[str, List[float]] = {}
    for key, t in mine:
        near.setdefault(key, []).append(t)
    for v in near.values():
        v.sort()
    gap = same_play_seconds()
    times = [t for _, t in mine]
    for account, key, t in history:
        if account not in accounts:
            continue
        seen = near.get(key, [])
        i = bisect_left(seen, t - gap)
        if i < len(seen) and seen[i] <= t + gap:
            continue                    # the tracker has this play already
        times.append(t)
    return sorted(times)


def check(admin_server, listeners: Mapping[str, Set[int]], last_cycles: Mapping[str, Optional[float]],
          now: float, db_path: str) -> Tuple[Dict[str, Decision], List[float]]:
    """({listener: Decision}, every play by every listener over the usual days):
    the night's decisions, and the plays the quietest hour is found from.
    `listeners` maps each Plex name to its Plex account ids."""
    window = (recent_days() + usual_days()) * DAY
    oldest = min([now - window] + [t for t in last_cycles.values() if t is not None])
    since = max(oldest, now - 365 * DAY)
    tracked = tracked_plays(db_path, since)
    history = history_plays(admin_server, since)
    decisions, everyone = {}, []
    for name, accounts in listeners.items():
        times = listener_times(set(accounts), [name], tracked, history)
        decisions[name] = decide(times, last_cycles.get(name), now)
        everyone.extend(t for t in times if t > now - window)
    return decisions, everyone
