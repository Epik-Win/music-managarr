"""Persisted state of the nightly download check (cycle_activity.py).

Kept in `DATA_DIR/cycle_schedule.json`, so a restart (deploy, network change,
crash) neither moves the next check nor forgets when each listener last had a
cycle:

    {
      "next_check": "<iso>",       # when the next nightly check runs
      "hour": 5,                   # the hour it runs at, and why
      "hour_reason": "...",
      "night": {                   # the last night's run
        "started": "<iso>",
        "finished": "<iso>",       # null while it runs
        "due": [...],              # listeners whose cycle is worth it tonight
        "done": [...]              # of those, the ones whose cycle finished
      },
      "users": {
        "<listener>": {
          "last_cycle": "<iso>",   # end of their last finished cycle
          "checked": "<iso>",      # their last check, and its outcome:
          "run": true, "reason": "...", "plays_since": 52, "recent": 20,
          "usual": 9.5, "days_since": 8.0
        }
      }
    }

A restart while a night's cycles run resumes with the listeners still due,
unless the night started more than RESUME_HOURS ago: then they are checked
again the next night.
"""
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

logger = logging.getLogger('musicai.app')

RESUME_HOURS = 12


def schedule_path() -> str:
    return os.path.join(os.environ.get('DATA_DIR', '/app/data'), 'cycle_schedule.json')


def _parse(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def load() -> Dict:
    try:
        with open(schedule_path()) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        logger.warning(f"Could not read cycle schedule {schedule_path()}: {exc}")
        return {}


def save(data: Dict) -> None:
    try:
        os.makedirs(os.path.dirname(schedule_path()), exist_ok=True)
        tmp = schedule_path() + '.tmp'
        with open(tmp, 'w') as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, schedule_path())
    except Exception as exc:
        logger.warning(f"Could not write cycle schedule {schedule_path()}: {exc}")


def now() -> datetime:
    return datetime.now(timezone.utc)


# -- the next check ---------------------------------------------------------------------

def next_check(data: Optional[Dict] = None) -> Optional[datetime]:
    return _parse((data if data is not None else load()).get('next_check'))


def set_next_check(when: datetime, hour: int, why: str) -> Dict:
    data = load()
    data.update({'next_check': when.astimezone(timezone.utc).isoformat(), 'hour': hour, 'hour_reason': why})
    save(data)
    return data


# -- each listener ----------------------------------------------------------------------

def user(name: str, data: Optional[Dict] = None) -> Dict:
    entry = ((data if data is not None else load()).get('users') or {}).get(name)
    return entry if isinstance(entry, dict) else {}


def last_cycle(name: str, data: Optional[Dict] = None) -> Optional[datetime]:
    """End of the listener's last finished cycle. With no record of their
    own, the end of the last pass in which every listener had a cycle
    ('completed') counts."""
    data = data if data is not None else load()
    return _parse(user(name, data).get('last_cycle')) or _parse(data.get('completed'))


def record_check(name: str, decision: Dict, when: Optional[datetime] = None) -> Dict:
    data = load()
    users = data.setdefault('users', {})
    entry = users.setdefault(name, {})
    entry.update(decision)
    entry['checked'] = (when or now()).isoformat()
    save(data)
    return data


def mark_cycle(name: str, when: Optional[datetime] = None) -> Dict:
    data = load()
    data.setdefault('users', {}).setdefault(name, {})['last_cycle'] = (when or now()).isoformat()
    night = data.get('night') or {}
    if name in (night.get('due') or []) and name not in (night.get('done') or []):
        night.setdefault('done', []).append(name)
    save(data)
    return data


# -- the night's run --------------------------------------------------------------------

def begin_night(due: List[str]) -> Dict:
    data = load()
    data['night'] = {'started': now().isoformat(), 'finished': None, 'due': list(due), 'done': []}
    save(data)
    return data


def finish_night() -> Dict:
    data = load()
    night = data.get('night') or {}
    night['finished'] = now().isoformat()
    data['night'] = night
    save(data)
    return data


def night_started(data: Optional[Dict] = None) -> Optional[datetime]:
    return _parse(((data if data is not None else load()).get('night') or {}).get('started'))


def night_in_progress(data: Dict) -> bool:
    """True when a night's run started and never recorded its end."""
    night = data.get('night') or {}
    return bool(night.get('started')) and not night.get('finished')


def still_due(data: Dict) -> List[str]:
    """Listeners of an interrupted night whose cycle hasn't finished, if the
    night is recent enough to carry on with."""
    if not night_in_progress(data):
        return []
    started = night_started(data)
    if started is None or now() - started > timedelta(hours=RESUME_HOURS):
        return []
    night = data.get('night') or {}
    done = set(night.get('done') or [])
    return [n for n in (night.get('due') or []) if n not in done]
