"""Synced lyrics that line up with the song.

LRCLIB often holds several records of one song whose timings differ: one
version starts its first line at 2.7 s, another at 8.85 s (a longer intro, a
radio edit). Names and length can't tell them apart; the singing can.

Whisper (WHISPER_URL, phrase timestamps only) transcribes three clips of the
song, each within one Whisper window (a longer clip comes back as a few long
segments whose start says little); a clip that comes back without timestamps
is tried once more a second later, and segments longer than LONG_SEGMENT are
left out. Each sung phrase is matched to the lyric line near it in time (choruses
repeat) with the most words in common, and a lyrics version's offset is the
median of phrase start minus line time. It lines up when most matched phrases
agree with that median. The song's own .lrc and every fitting LRCLIB record
are measured:

- the file lines up (within IN_SYNC seconds): nothing changes, and LRCLIB
  isn't asked;
- an LRCLIB record lines up: it is written instead;
- the best is consistently early or late (by at most MAX_SHIFT seconds;
  further means the phrases matched the wrong lines): its times are shifted;
- the words match but no version's timing agrees: the lyrics are kept as
  plain text (<song>.txt), since wrong timing is worse than none;
- Whisper can't make out the words (another language, unclear vocals) or
  isn't reachable: the file stays as it is.

The metadata daemon checks up to LYRICS_SYNC_PER_PASS songs a day, the newest
lyrics files first; each is checked once (again when the file changes).
"""
import json
import logging
import os
import re
import statistics
import subprocess
import tempfile
import time
from typing import Dict, List, Optional, Sequence, Tuple

import requests

import library_state
import lyrics_files

logger = logging.getLogger("musicai.lyrics_sync")

CLIP_SECONDS = 28           # within one 30-s Whisper window
CLIP_AT = (0.2, 0.4, 0.6)   # where the clips start, as shares of the song's length
LONG_SEGMENT = 12           # seconds: a segment this long carries no useful timing
WINDOW = 20                 # seconds around a phrase in which its line is looked for
SIMILAR = 0.4               # share of words a phrase and its line must have in common
TOLERANCE = 1.5             # seconds a matched phrase may be off the median and still agree
MIN_MATCHED = 3             # fewer matched phrases than this: nothing can be said
AGREE_SHARE = 0.6           # share of matched phrases that must agree for a version to line up
IN_SYNC = 1.0               # a median offset within this is in sync (Whisper's timing jitters a little)
MAX_SHIFT = 8.0             # a version measured further off than this matched the wrong lines
UNSYNC_EVIDENCE = 8         # matched phrases needed before synced lyrics are given up as plain text
COVERAGE = 0.35             # share of the sung phrases a version must match to be written
WHISPER_TIMEOUT = 120       # one clip; the transcription server is shared, so a slow answer stops the pass
SLOW = 60
ERRORS_TO_STOP = 3

Line = Tuple[float, str]


def enabled() -> bool:
    return os.environ.get("LYRICS_SYNC_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


def per_pass() -> int:
    return lyrics_files._env_int("LYRICS_SYNC_PER_PASS", 300)


# -- the lyrics ------------------------------------------------------------------------

_STAMP = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")


def parse(lrc: str) -> List[Line]:
    """The timed lines of an .lrc: (seconds, text), a line with several
    timestamps once for each; tags such as [ar:…] and empty lines left out."""
    lines = []
    for raw in (lrc or "").splitlines():
        stamps, rest = [], raw.strip()
        while True:
            m = _STAMP.match(rest)
            if not m:
                break
            stamps.append(int(m.group(1)) * 60 + float(m.group(2)))
            rest = rest[m.end():]
        if stamps and rest.strip():
            lines += [(t, rest.strip()) for t in stamps]
    return sorted(lines)


def _stamp(seconds: float) -> str:
    seconds = max(0.0, seconds)
    minutes, rest = divmod(round(seconds * 100) / 100, 60)
    return f"[{int(minutes):02d}:{rest:05.2f}]"


def shift(lrc: str, seconds: float) -> str:
    """The .lrc with every timestamp moved by `seconds` (never before 0)."""
    return _STAMP.sub(lambda m: _stamp(int(m.group(1)) * 60 + float(m.group(2)) + seconds), lrc)


def plain(lrc: str) -> str:
    """The words of an .lrc without its timing."""
    return "\n".join(text for _t, text in parse(lrc))


# -- what is sung, and when --------------------------------------------------------------

def _transcribe(base: str, headers: dict, clip: str) -> Optional[list]:
    """Whisper's segments of one clip; None when it can't be asked or is slow."""
    import lyrics_id
    began = time.monotonic()
    try:
        with open(clip, "rb") as fh:
            resp = requests.post(base + "/v1/audio/transcriptions", headers=headers,
                                 files={"file": ("clip.mp3", fh, "audio/mpeg")},
                                 data={"model": lyrics_id.WHISPER_MODEL, "response_format": "verbose_json"},
                                 timeout=WHISPER_TIMEOUT)
        resp.raise_for_status()
        segments = (resp.json() or {}).get("segments") or []
    except (requests.RequestException, ValueError) as exc:
        logger.info(f"🎤 Whisper unavailable for the lyrics check ({type(exc).__name__})")
        return None
    if time.monotonic() - began > SLOW:
        logger.warning("🎤 Whisper answered slowly: the lyrics checks stop for today")
        return None
    return segments


def _timed(segments: list) -> List[Line]:
    """The segments that carry timing: words, and no longer than LONG_SEGMENT."""
    return [(float(s.get("start") or 0), s.get("text", "").strip()) for s in segments
            if (s.get("text") or "").strip()
            and float(s.get("end") or 0) - float(s.get("start") or 0) <= LONG_SEGMENT]


def sung_phrases(path: str, length: float) -> Optional[List[Line]]:
    """(start in the song, words) of each phrase Whisper hears in the clips;
    None when Whisper can't be asked or answers slowly."""
    import lyrics_id
    base = lyrics_id.whisper_url()
    if not base:
        return None
    key = os.environ.get("WHISPER_API_KEY", "").strip()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    starts = [max(0.0, length * at) for at in CLIP_AT] if length > 2 * CLIP_SECONDS else [0.0]
    phrases: List[Line] = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, first in enumerate(starts):
            for start in (first, first + 1.0):       # once more when no timing came back
                clip = os.path.join(tmp, f"clip{i}.mp3")
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.2f}", "-t", str(CLIP_SECONDS),
                                "-i", path, "-ac", "1", "-ar", "16000", clip], check=False, timeout=120)
                if not os.path.exists(clip):
                    return None
                segments = _transcribe(base, headers, clip)
                if segments is None:
                    return None
                timed = _timed(segments)
                os.remove(clip)
                if timed:
                    phrases += [(start + t, text) for t, text in timed]
                    break
    return phrases


def _words(text: str) -> set:
    return set(lyrics_files._key(text).split())


def alignment(lines: Sequence[Line], phrases: Sequence[Line]) -> Tuple[Optional[float], int, int]:
    """(median offset, phrases matched to a line, matched phrases within
    TOLERANCE of the median). An offset is phrase start minus line time:
    positive when the lyrics come early."""
    offsets = []
    for start, text in phrases:
        words = _words(text)
        if len(words) < 2:
            continue
        near = [line for line in lines if abs(line[0] - start) <= WINDOW]
        if not near:
            continue

        def score(line: Line) -> Tuple[float, float]:
            other = _words(line[1])
            return len(words & other) / max(1, len(words | other)), -abs(line[0] - start)
        best = max(near, key=score)
        if score(best)[0] >= SIMILAR:
            offsets.append(start - best[0])
    if not offsets:
        return None, 0, 0
    median = statistics.median(offsets)
    return median, len(offsets), sum(1 for o in offsets if abs(o - median) <= TOLERANCE)


def lines_up(matched: int, agreeing: int, median: Optional[float] = 0.0) -> bool:
    return (median is not None and abs(median) <= MAX_SHIFT and matched >= MIN_MATCHED
            and agreeing >= max(MIN_MATCHED, AGREE_SHARE * matched))


def choose(versions: Sequence[Tuple[str, str]], phrases: Sequence[Line]
           ) -> Tuple[Optional[Tuple[str, str, float]], bool]:
    """The version (label, lrc, median offset) that lines up best, the first
    (the song's own file) on a near tie; and whether enough words matched to
    give synced lyrics up (UNSYNC_EVIDENCE)."""
    best, words_matched = None, False
    # A version is only written when it matches enough of what is sung: one
    # holding half the song's lyrics lines up on that half alone.
    needed = COVERAGE * sum(1 for _s, text in phrases if len(_words(text)) >= 2)
    for label, lrc in versions:
        median, matched, agreeing = alignment(parse(lrc), phrases)
        words_matched = words_matched or matched >= UNSYNC_EVIDENCE
        if not lines_up(matched, agreeing, median) or matched < needed:
            continue
        if best is None or abs(median) < abs(best[2]) - 0.3:
            best = (label, lrc, median)
    return best, words_matched


# -- one song ------------------------------------------------------------------------------

def _write(path: str, text: str) -> None:
    with open(path + ".part", "w", encoding="utf-8") as fh:
        fh.write(text.rstrip("\n") + "\n")
    os.replace(path + ".part", path)
    try:
        song = os.path.splitext(path)[0]
        audio = next((song + ext for ext in library_state.AUDIO_EXTENSIONS if os.path.exists(song + ext)), None)
        if audio and hasattr(os, "geteuid") and os.geteuid() == 0:
            st = os.stat(audio)
            os.chown(path, st.st_uid, st.st_gid)     # the song's owner, as Lidarr expects
    except OSError:
        pass


def check(path: str) -> str:
    """Line the song's .lrc up with its singing. Returns what happened: "in
    sync", "replaced", "shifted", "unsynced", "unverifiable", "untagged" or
    "error" (Whisper or LRCLIB couldn't be asked: asked again later)."""
    lrc_path = os.path.splitext(path)[0] + ".lrc"
    try:
        with open(lrc_path, encoding="utf-8") as fh:
            current = fh.read()
    except OSError:
        return "untagged"
    song = lyrics_files._song(path)
    if song is None:
        return "untagged"
    phrases = sung_phrases(path, song["length"])
    if phrases is None:
        return "error"
    if sum(1 for _s, text in phrases if len(_words(text)) >= 2) < MIN_MATCHED:
        return "unverifiable"
    median, matched, agreeing = alignment(parse(current), phrases)
    if lines_up(matched, agreeing, median) and abs(median) <= IN_SYNC:
        return "in sync"                     # LRCLIB isn't even asked
    versions = [("file", current)]
    try:
        versions += [(f"LRCLIB {r.get('id')}", r["syncedLyrics"]) for r in lyrics_files.synced_records(song)]
    except (requests.RequestException, ValueError) as exc:
        logger.debug(f"LRCLIB could not be asked about {song['artist']} - {song['title']}: {exc}")
    best, words_matched = choose(versions, phrases)
    name = f"{song['artist']} - {song['title']}"
    if best is None:
        if not words_matched:
            return "unverifiable"
        _write(os.path.splitext(path)[0] + ".txt", plain(current))
        os.remove(lrc_path)
        logger.info(f"🎤 No lyrics version of {name} lines up with the singing: kept as plain text")
        return "unsynced"
    label, lrc, median = best
    text = shift(lrc, median) if abs(median) > IN_SYNC else lrc
    _write(lrc_path, text)
    if abs(median) > IN_SYNC:
        logger.info(f"🎤 Lyrics of {name} shifted {median:+.2f} s ({label}) to line up with the singing")
        return "shifted"
    logger.info(f"🎤 Lyrics of {name} replaced by {label}, which lines up with the singing")
    return "replaced"


# -- the daily pass ------------------------------------------------------------------------------

def _state_path() -> str:
    return os.path.join(os.environ.get("DATA_DIR", "/app/data"), "lyrics_sync.json")


def _load() -> Dict[str, dict]:
    try:
        with open(_state_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(state: Dict[str, dict]) -> None:
    os.makedirs(os.path.dirname(_state_path()), exist_ok=True)
    with open(_state_path() + ".part", "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.replace(_state_path() + ".part", _state_path())


def _songs_with_synced_lyrics(root: str) -> List[Tuple[float, str]]:
    """(the .lrc's modification time, the song) of every song with an .lrc."""
    found = []
    for folder, _dirs, files in os.walk(root):
        names = set(files)
        for name in files:
            if not name.lower().endswith(library_state.AUDIO_EXTENSIONS):
                continue
            lrc = os.path.splitext(name)[0] + ".lrc"
            if lrc in names:
                found.append((os.path.getmtime(os.path.join(folder, lrc)), os.path.join(folder, name)))
    return found


def recheck(limit: Optional[int] = None, pause: float = 1.0, root: Optional[str] = None) -> Dict[str, int]:
    """Check up to `limit` songs whose .lrc wasn't checked since it last
    changed, the newest lyrics files first. Songs whose lyrics change are
    listed for the albums' refresh in Plex (lyrics_files.show_in_plex)."""
    limit = per_pass() if limit is None else limit
    root = root or library_state._root()
    state = _load()
    songs = _songs_with_synced_lyrics(root)
    present = {lyrics_files._state_key(path) for _m, path in songs}
    for key in [k for k in state if k not in present]:
        del state[key]                        # gone, or no longer synced
    due = [(mtime, path) for mtime, path in songs
           if (state.get(lyrics_files._state_key(path)) or {}).get("mtime") != round(mtime, 3)]
    due.sort(reverse=True)
    counts: Dict[str, int] = {}
    errors_in_a_row = 0
    try:
        for _mtime, path in due[:limit]:
            result = check(path)
            counts[result] = counts.get(result, 0) + 1
            if result == "error":
                errors_in_a_row += 1
                if errors_in_a_row >= ERRORS_TO_STOP:
                    logger.warning("🎤 Whisper isn't answering: the lyrics checks stop until the next pass")
                    break
                continue
            errors_in_a_row = 0
            if result in ("replaced", "shifted", "unsynced"):
                lyrics_files._to_show(path)
            lrc = os.path.splitext(path)[0] + ".lrc"
            if os.path.exists(lrc):
                state[lyrics_files._state_key(path)] = {"mtime": round(os.path.getmtime(lrc), 3),
                                                        "checked": time.time(), "result": result}
            if pause:
                time.sleep(pause)
    finally:
        _save(state)
    logger.info(f"🎤 Lyrics timing: {len(due)} song(s) to check, " +
                (", ".join(f"{n} {k}" for k, n in sorted(counts.items())) or "none checked"))
    return counts
