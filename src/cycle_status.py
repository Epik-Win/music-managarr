"""What each user's download cycle is doing, or did last, kept as one file per
user and outcome in DATA_DIR:

    cycle_running_<user>.json   the cycle in progress: start, stage, songs so far
    cycle_complete_<user>.json  the last finished cycle: songs by source, library
    cycle_skipped_<user>.json   the last skip, and why

Each file is written only by that user's own app.py process, so cycles never
overwrite each other's results, and the Discord bot only reads them: the
status message is drawn from the files alone, so a restart of any process
loses nothing. The newest finished record (complete or skipped) is the user's
last result. A running file whose process is gone (same host, dead pid) is a
cycle that stopped before it could record anything.
"""
import glob
import json
import logging
import os
import socket
from datetime import datetime, timezone
from typing import Dict, Optional

logger = logging.getLogger(__name__)

RUNNING, COMPLETE, SKIPPED = 'running', 'complete', 'skipped'
STOPPED = 'stopped'          # a running file whose process is gone

# The downloads of a cycle by source, in the order the status message lists them.
SOURCES = (
    ('discord_requests', '📨', 'Requests'),
    ('similar_tracks', '🎯', 'Your taste'),
    ('trending', '📈', 'Trending'),
    ('top_artists', '🎤', 'Top artists'),
    ('user_playlists', '🎧', 'Popular playlists'),
    ('album_completion', '💿', 'Album completion'),
)


def data_dir() -> str:
    return os.environ.get('DATA_DIR', '/app/data')


def path(kind: str, user: str, directory: Optional[str] = None) -> str:
    return os.path.join(directory or data_dir(), f'cycle_{kind}_{user}.json')


def now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.astimezone()).astimezone(timezone.utc).isoformat()
    return str(value)


def parse_time(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    # A time written without a zone is the container's local time.
    return parsed if parsed.tzinfo else parsed.astimezone()


def _write(file_path: str, data: Dict) -> None:
    """Write atomically: the bot reads these files while the cycle writes them."""
    try:
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        tmp = f'{file_path}.tmp'
        with open(tmp, 'w') as fh:
            json.dump(data, fh)
        os.replace(tmp, file_path)
    except Exception as exc:
        logger.warning(f"Could not write {file_path}: {exc}")


def _read(file_path: str) -> Optional[Dict]:
    try:
        with open(file_path) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except FileNotFoundError:
        return None
    except Exception as exc:
        logger.debug(f"Could not read {file_path}: {exc}")
        return None


# -- written by the user's own cycle (app.py) ----------------------------------

def write_running(user: str, start_time, sections=None) -> None:
    _write(path(RUNNING, user), {
        'user': user,
        'start_time': _iso(start_time or now()),
        'pid': os.getpid(),
        'host': socket.gethostname(),
        'sections': list(sections or []),
        'phase': 'Starting',
        'detail': 'Reading what this listener plays',
        'downloaded': 0,
        'updated': _iso(now()),
    })


def update_running(user: str, phase: str, detail: str, downloaded: Optional[int] = None) -> None:
    """The stage the cycle has reached, and how many songs it brought so far."""
    file_path = path(RUNNING, user)
    data = _read(file_path)
    if data is None:
        return
    data.update({'phase': phase, 'detail': detail, 'updated': _iso(now())})
    if downloaded is not None:
        data['downloaded'] = int(downloaded)
    _write(file_path, data)


def remove_running(user: str) -> None:
    try:
        os.remove(path(RUNNING, user))
    except FileNotFoundError:
        pass
    except Exception as exc:
        logger.warning(f"Could not remove the running-cycle file of {user}: {exc}")


def write_complete(user: str, start_time, downloads: Dict, library: Optional[Dict] = None,
                   next_cycle_hours: float = 0.0, error: Optional[str] = None) -> None:
    """The cycle's result. `error` is set when it stopped on an error: what it
    downloaded before that is still counted."""
    counts = {key: int((downloads or {}).get(key) or 0) for key, _, _ in SOURCES}
    _write(path(COMPLETE, user), {
        'user': user,
        'start_time': _iso(start_time),
        'end_time': _iso(now()),
        'downloads': counts,
        'total_downloaded': sum(counts.values()),
        'library': dict(library or {}),
        'next_cycle_hours': next_cycle_hours,
        'error': (error or '')[:300] or None,
    })


def write_skipped(user: str, reason: str, next_cycle_hours: float = 0.0) -> None:
    _write(path(SKIPPED, user), {
        'user': user,
        'reason': reason,
        'timestamp': _iso(now()),
        'next_cycle_hours': next_cycle_hours,
    })


# -- read by the Discord bot ---------------------------------------------------

def _process_alive(data: Dict) -> bool:
    """False only when the cycle's process is known to be gone: it ran on this
    host (the same container) and its pid no longer exists."""
    pid, host = data.get('pid'), data.get('host')
    if not pid or not host or host != socket.gethostname():
        return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except Exception:
        return True
    return True


def _user_of(file_path: str, kind: str, data: Dict) -> str:
    name = os.path.basename(file_path)[len(f'cycle_{kind}_'):-len('.json')]
    return str(data.get('user') or name)


def records(directory: Optional[str] = None) -> Dict[str, Dict]:
    """Every user's current record: {'state', 'time', ...the file's data}.

    A running cycle wins; otherwise the newest of the user's records (a
    stopped cycle, the last complete one, the last skip). 'time' is when the record's state began (start of a running
    cycle) or ended (a finished or skipped one)."""
    directory = directory or data_dir()
    found: Dict[str, Dict] = {}

    earliest = datetime.min.replace(tzinfo=timezone.utc)

    def offer(user: str, record: Dict) -> None:
        held = found.get(user)
        if held is None or record['state'] == RUNNING or (
                held['state'] != RUNNING and (record['time'] or earliest) > (held['time'] or earliest)):
            found[user] = record

    for file_path in glob.glob(os.path.join(directory, 'cycle_running_*.json')):
        data = _read(file_path)
        if data is None:
            continue
        state = RUNNING if _process_alive(data) else STOPPED
        offer(_user_of(file_path, RUNNING, data),
              {**data, 'state': state, 'time': parse_time(data.get('start_time'))})
    for file_path in glob.glob(os.path.join(directory, 'cycle_complete_*.json')):
        data = _read(file_path)
        if data is not None:
            offer(_user_of(file_path, COMPLETE, data),
                  {**data, 'state': COMPLETE, 'time': parse_time(data.get('end_time'))})
    for file_path in glob.glob(os.path.join(directory, 'cycle_skipped_*.json')):
        data = _read(file_path)
        if data is not None:
            offer(_user_of(file_path, SKIPPED, data),
                  {**data, 'state': SKIPPED, 'time': parse_time(data.get('timestamp'))})
    return found


def running_users(directory: Optional[str] = None) -> list:
    return sorted(u for u, r in records(directory).items() if r['state'] == RUNNING)
