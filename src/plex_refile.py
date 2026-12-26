"""Albums Plex files under an artist their own files don't name.

Plex decides a local album's artist once, from the tags of the file that
created the album, and keeps it. Re-tagging the files later does not move the
album, and neither does moving them: Plex treats a moved file as the same
item. Songs that arrive untagged are grouped under whichever artist created
the album, so a few artists can collect dozens of unrelated albums whose
files are tagged correctly later.

Detection (`find_misfiled`): a local (unmatched) album whose Plex artist is not
credited in any artist tag of its first track. Albums Plex matched online are
left alone: their artist comes from Plex's catalogue, which may spell a name
its own way ("Bujyarux Philharmoniker" for "Bujyar Philharmonic").

A combined Plex artist ("Pzaehai/Young M.a/Akmb") whose files name one of
its artists alone is COMBINED: the album belongs under that artist. An artist
renamed or credited in a longer form ("MÖYÜN" / "MÖYÜN DU MON") is not
misfiled. Files whose artist tag is missing or a placeholder ("Unknown",
"Lost") are PLACEHOLDER: Plex doesn't file those under an unknown artist but
under some real one, which is how sink artists fill up. metadata_repair
looks them up, or parks them under "Unidentified".

Which side is wrong: tags can be wrong too (an album artist set from folder
names stamps the folder's artist on every song in it). So the verdict (`Misfiled.verdict`) is:
  * SINK — the Plex artist holds misfiled albums from two or more different
    artists. One artist really collecting several unrelated artists' albums
    is how the untagged-file grouping fails, so Plex is wrong.
  * UNCLEAR — a single stray album; metadata_repair fingerprints it and the
    answer decides which side to correct.

Mixed albums (`find_mixed`): a Plex album, matched online or not, that holds
songs of other albums. A song doesn't belong when its folder and its album tag
agree on another album than the one Plex shows; another edition or spelling of
the same album does. Only those songs are re-filed (MIXED), each of them once.
When Plex puts them back where they were, it has matched the album online to
the one the songs are from (a single to the album it is on), and joins albums
with the same match. They are then re-filed a second time, and while they are
out the album that stays loses that match.

Shared artist entries (`find_shared_artists`): one artist entry in Plex that
holds the songs of two artists, matched to one of them and often named after
the other, so one stray song renames a whole discography. Which of the two the
entry is can't be read from Plex, but shows when songs are re-filed
(`separate_artists`): the smaller group goes first, and when it comes straight
back the entry is theirs, so the other group goes instead. Then Plex refreshes
the entry, which gives it its own name. When Plex files both groups there
again (it matched one artist's album online and files the other's under the
same artist), the entry still gets the name of the artist Plex matched it to.
Each entry is tried once.

Re-filing (`refile`): Plex only regroups a song when it sees a new file. The
albums' files are moved out of the library into a hidden staging folder,
Plex rescans and empties its trash so the old items are gone, then the files
are moved back and Plex rescans again, filing them by their tags. A new item
loses what Plex kept on the old one, so every account's ratings are captured
first and put back by file path, each song goes back to its place in every
playlist it was in (playlist_keeper), and the old added dates are restored so
the albums don't flood Recently Added. Play counts are not replayed: Plex can
only add a play "now", which would read as recent listening; the taste
profile finds the song's earlier plays in Plex's history by its names. A manifest in the staging folder lets the next run return any
file a crash left there. Off unless PLEX_REFILE_ENABLED=true; otherwise
misfiled albums are only reported.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger('musicai.plex_refile')

SINK = 'sink'
COMBINED = 'combined'
PLACEHOLDER = 'placeholder'
UNCLEAR = 'unclear'
MIXED = 'mixed'
SHARED = 'shared'
# Tag keys that name artists, besides artist / album artist themselves.
# Taggers such as MusicBrainz Picard write these and nothing here rewrites
# them, so they keep the credits when album-artist tags are rewritten in bulk.
OTHER_ARTIST_KEYS = ('album artist', 'album_artist', 'albumartists', 'albumartist_credit',
                     'artists', 'artist_credit', 'performer')
STAGE_DIRNAME = '.musicai_refile'
MANIFEST = 'manifest.json'
MIXED_TRIED = 'mixed_songs_refiled.json'
# An edition named without brackets: "Tides Deluxe Edition" is "Tides".
_EDITION_WORDS = re.compile(r'\b(?:deluxe|expanded|extended|special|limited|anniversary|remastered)\s+(?:edition|version)\b',
                            re.IGNORECASE)
SCAN_TIMEOUT = 900


def enabled() -> bool:
    return os.environ.get('PLEX_REFILE_ENABLED', 'false').strip().lower() in ('1', 'true', 'yes', 'on')


# ── names ───────────────────────────────────────────────────────────────────

def fold(value: Optional[str]) -> str:
    """Case-, accent- and punctuation-insensitive form, without a leading
    "The" ("Motjr Huháp" = "Motjr Huhap", "The Gnuaqg Vanv Afxor" = "Gnuaqg
    Vanv Afxor")."""
    text = unicodedata.normalize('NFKD', value or '')
    text = ''.join(c for c in text if not unicodedata.combining(c)).casefold().strip()
    text = re.sub(r'^the\s+', '', text)
    return re.sub(r'[\W_]+', '', text)


def names(value: Optional[str]) -> Set[str]:
    """The whole credit plus every artist in it, folded."""
    from metadata_repair import credited_artists
    whole = fold(value)
    parts = {fold(p) for p in credited_artists(value)}
    return {n for n in parts | {whole} if n}


def _joined(tags, key) -> str:
    try:
        value = tags.get(key) if tags is not None else None
    except Exception:
        value = None
    if not value:
        return ''
    if isinstance(value, (list, tuple)):
        return '/'.join(str(v) for v in value if v)
    return str(value)


def file_artists(path: str) -> Dict[str, str]:
    """{'albumartist', 'artist', 'other'} as tagged in the file ('' if absent).
    Multi-value tags are joined with '/', so "Bakmz G/Vudpi Yusamle" stays whole."""
    try:
        from mutagen import File as MuFile
        easy = MuFile(path, easy=True)
        raw = MuFile(path)
    except Exception:
        return {}
    if easy is None:
        return {}
    other = ''
    raw_tags = getattr(raw, 'tags', None)
    for key in OTHER_ARTIST_KEYS:
        other = _joined(raw_tags, key)
        if other:
            break
    return {
        'albumartist': _joined(easy, 'albumartist'),
        'artist': _joined(easy, 'artist'),
        'other': other,
    }


def credits(tags: Dict[str, str]) -> Set[str]:
    found: Set[str] = set()
    for key in ('albumartist', 'artist', 'other'):
        found |= names(tags.get(key))
    return found


# ── detection ───────────────────────────────────────────────────────────────

@dataclass
class Misfiled:
    album: object                      # plexapi Album
    tracks: List[object]
    plex_artist: str
    tagged_artist: str                 # album artist (else artist) the files name
    verdict: str = UNCLEAR
    paths: List[str] = field(default_factory=list)   # container paths

    @property
    def label(self) -> str:
        if self.verdict == MIXED:
            albums = sorted({os.path.basename(os.path.dirname(p)) for p in self.paths})
            return (f"{len(self.paths)} song(s) of {', '.join(albums)} in {getattr(self.album, 'title', '')!r} "
                    f"({self.plex_artist})")
        if self.verdict == SHARED:
            return (f"{len(self.paths)} song(s) of {self.tagged_artist} "
                    f"({getattr(self.album, 'title', '')!r}) in the artist entry {self.plex_artist!r}")
        return f"{getattr(self.album, 'title', '')!r} (Plex: {self.plex_artist}, tags: {self.tagged_artist})"


def _track_paths(track) -> List[str]:
    from paths import host_to_container
    out = []
    for media in getattr(track, 'media', None) or ():
        for part in getattr(media, 'parts', None) or ():
            if getattr(part, 'file', None):
                out.append(host_to_container(part.file))
    return out


def _same_act(a: str, b: str) -> bool:
    """One name inside the other, word for word: an artist's old and new name
    ("MÖYÜN" / "MÖYÜN DU MON") or a credited orchestra; or Plex's own spelling
    of the act, as close as Fix Metadata accepts (its name in another
    language). Not misfiled."""
    from metadata_repair import MATCH_THRESHOLD, name_within, similar
    return name_within(a, b) or name_within(b, a) or similar(a, b) >= MATCH_THRESHOLD


def classify(plex_artist: str, tags: Dict[str, str]) -> Optional[str]:
    """None if the album sits under an artist its tags credit; PLACEHOLDER if
    the files name no real artist; COMBINED if
    Plex's artist is a combined credit ("Pzaehai/Young M.a/Akmb") and the
    files name one of those artists alone; otherwise UNCLEAR (a misfiled
    album, which find_misfiled may upgrade to SINK)."""
    from metadata_repair import artist_known
    tagged = tags.get('albumartist') or tags.get('artist') or ''
    if not plex_artist or not artist_known(plex_artist):
        return None
    if not artist_known(tagged):
        # The files name nobody (or "Unknown"); Plex made the artist up.
        return PLACEHOLDER
    if fold(tagged) == fold(plex_artist):
        return None
    # Only a list joined the way Plex joins multi-value tags ("/", ";"):
    # "Niqu and the Kikj" or "Tnibex Nuwcewhros, Jr." is one act's name.
    parts = [p for p in re.split(r'\s*[/;]\s*', plex_artist) if p.strip()]
    if len(parts) > 1 and fold(tagged) in {fold(p) for p in parts}:
        return COMBINED
    if credits(tags) & names(plex_artist) or _same_act(tagged, plex_artist):
        return None
    return UNCLEAR


def find_misfiled(section, read_tags: Callable[[str], Dict[str, str]] = file_artists) -> List[Misfiled]:
    """Every local album whose Plex artist none of its file's artist tags name."""
    by_album: Dict[str, List[object]] = {}
    for track in section.searchTracks():
        by_album.setdefault(str(getattr(track, 'parentRatingKey', '')), []).append(track)

    found: List[Misfiled] = []
    for album in section.albums():
        if not str(getattr(album, 'guid', '') or '').startswith('local://'):
            continue
        tracks = by_album.get(str(album.ratingKey)) or []
        paths = [p for t in tracks for p in _track_paths(t)]
        first = next((p for p in paths if os.path.exists(p)), None)
        if not first:
            continue
        tags = read_tags(first)
        plex_artist = getattr(album, 'parentTitle', '') or ''
        verdict = classify(plex_artist, tags)
        if verdict is None:
            continue
        tagged = tags.get('albumartist') or tags.get('artist') or ''
        found.append(Misfiled(album, tracks, plex_artist, tagged, verdict=verdict, paths=paths))

    # A Plex artist (by record, since one name can have several records)
    # holding misfiled albums from several different artists is a sink.
    tagged_by_artist: Dict[str, Set[str]] = {}
    for m in found:
        if m.verdict == UNCLEAR:
            tagged_by_artist.setdefault(str(getattr(m.album, 'parentRatingKey', m.plex_artist)), set()).add(fold(m.tagged_artist))
    for m in found:
        if m.verdict == UNCLEAR and len(tagged_by_artist[str(getattr(m.album, 'parentRatingKey', m.plex_artist))]) >= 2:
            m.verdict = SINK
    return found


def file_album(path: str) -> str:
    """The album tagged in the file ('' when it has none)."""
    try:
        from mutagen import File as MuFile
        return _joined(MuFile(path, easy=True), 'album').strip()
    except Exception:
        return ''


def album_identity(name: str) -> str:
    """What two names of one album share: case, punctuation and edition ignored."""
    from album_artist_merger import _album_folder_key
    return _album_folder_key(_EDITION_WORDS.sub(' ', name or ''))


def _mixed_tried() -> str:
    return os.path.join(os.environ.get('DATA_DIR', '/app/data'), MIXED_TRIED)


def _tried_before() -> Set[str]:
    try:
        with open(_mixed_tried(), encoding='utf-8') as fh:
            return set(json.load(fh))
    except (OSError, ValueError):
        return set()


def note_tried(albums: Iterable[Misfiled]) -> None:
    """The songs of these mixed albums and shared entries have had their re-file."""
    new = {p for m in albums if m.verdict in (MIXED, SHARED) for p in m.paths}
    if not new:
        return
    paths = _tried_before() | new
    with open(_mixed_tried(), 'w', encoding='utf-8') as fh:
        json.dump(sorted(p for p in paths if os.path.exists(p)), fh, ensure_ascii=False, indent=0)


def find_mixed(section, read_album: Callable[[str], str] = file_album) -> List[Misfiled]:
    """Plex albums that hold songs of other albums, each with those songs. The
    songs of the album Plex names stay; when it names none of them, those of
    the album most of its songs are from."""
    from metadata_repair import album_known
    by_album: Dict[str, List[Tuple[object, str]]] = {}
    for track in section.searchTracks():
        path = next((p for p in _track_paths(track) if os.path.exists(p)), None)
        if path:
            by_album.setdefault(str(getattr(track, 'parentRatingKey', '')), []).append((track, path))
    tried = _tried_before()
    found: List[Misfiled] = []
    for album in section.albums():
        songs = by_album.get(str(album.ratingKey)) or []
        if len({os.path.dirname(path) for _track, path in songs}) < 2:
            continue
        shown = album_identity(getattr(album, 'title', '') or '')
        of: Dict[str, str] = {}                        # path -> its album, when that is certain
        for _track, path in songs:
            tagged = read_album(path)
            identity, folder = album_identity(tagged), album_identity(os.path.basename(os.path.dirname(path)))
            if shown and shown in (identity, folder):
                of[path] = shown
            elif identity and album_known(tagged) and identity == folder:
                of[path] = identity
        counts = Counter(of.values())
        home = shown if shown in counts else (counts.most_common(1)[0][0] if counts else '')
        strays = [(t, p) for t, p in songs if of.get(p, home) != home and p not in tried]
        if strays:
            artist = getattr(album, 'parentTitle', '') or ''
            found.append(Misfiled(album, [t for t, _ in strays], artist, artist, verdict=MIXED,
                                  paths=[p for _, p in strays]))
    return found


@dataclass
class SharedEntry:
    """One Plex artist entry with two artists' songs: `first` is re-filed
    first, `second` when those come straight back."""
    key: str
    name: str
    first: List[Misfiled]
    second: List[Misfiled]

    @property
    def paths(self) -> Set[str]:
        return {p for m in self.first + self.second for p in m.paths}


def find_shared_artists(section, read_tags: Callable[[str], Dict[str, str]] = file_artists) -> List[SharedEntry]:
    """Plex artist entries that hold songs of the artist they are named after
    and of one other, whom neither the name nor the songs' credits connect. A
    song counts when its folder and its tags name the same artist. Two artists
    on one album (a soundtrack, a soloist credited with an ensemble) belong
    together. Entries with several other artists are sinks (find_misfiled)."""
    from metadata_repair import artist_known
    by_artist: Dict[str, List[Tuple[object, str]]] = {}
    for track in section.searchTracks():
        path = next((p for p in _track_paths(track) if os.path.exists(p)), None)
        if path:
            by_artist.setdefault(str(getattr(track, 'grandparentRatingKey', '')), []).append((track, path))
    folder = lambda path: fold(os.path.basename(os.path.dirname(os.path.dirname(path))))
    shared = {key: songs for key, songs in by_artist.items() if len({folder(p) for _t, p in songs}) > 1}
    if not shared:
        return []
    albums = {str(a.ratingKey): a for a in section.albums()}
    tried = _tried_before()
    found: List[SharedEntry] = []
    for entry in section.searchArtists():
        name = getattr(entry, 'title', '') or ''
        groups: Dict[str, Dict[str, Misfiled]] = {}             # artist ('' = the entry's own name) -> albums
        for track, path in shared.get(str(entry.ratingKey), ()):
            tags = read_tags(path)
            owner = tags.get('albumartist') or tags.get('artist') or ''
            album = albums.get(str(getattr(track, 'parentRatingKey', '')))
            if album is None or not artist_known(owner) or fold(owner) != folder(path):
                continue
            group = '' if classify(name, tags) is None else fold(owner)
            m = groups.setdefault(group, {}).setdefault(
                str(album.ratingKey), Misfiled(album, [], name, owner, verdict=SHARED))
            m.tracks.append(track)
            m.paths.append(path)
        if len(groups) != 2 or '' not in groups or set.intersection(*(set(albums_of) for albums_of in groups.values())):
            continue
        own = list(groups.pop('').values())
        other = list(next(iter(groups.values())).values())
        size = lambda group: sum(len(m.paths) for m in group)
        first, second = (own, other) if size(own) < size(other) else (other, own)
        shared_entry = SharedEntry(str(entry.ratingKey), name, first, second)
        if not shared_entry.paths & tried:
            found.append(shared_entry)
    return found


# ── re-filing ───────────────────────────────────────────────────────────────

def stage_root() -> str:
    from paths import container_music_root
    return os.path.join(container_music_root(), STAGE_DIRNAME)


def _load_manifest(root: str) -> Dict[str, str]:
    try:
        with open(os.path.join(root, MANIFEST), encoding='utf-8') as fh:
            return json.load(fh)
    except Exception:
        return {}


def _save_manifest(root: str, manifest: Dict[str, str]) -> None:
    os.makedirs(root, exist_ok=True)
    tmp = os.path.join(root, MANIFEST + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(root, MANIFEST))


def _prepare_stage(root: str) -> None:
    os.makedirs(root, exist_ok=True)
    ignore = os.path.join(root, '.plexignore')
    if not os.path.exists(ignore):
        with open(ignore, 'w') as fh:
            fh.write('*\n')


def restore_staged(root: Optional[str] = None) -> int:
    """Move every staged file back to where it came from. Returns how many."""
    root = root or stage_root()
    manifest = _load_manifest(root)
    returned = 0
    for staged, original in list(manifest.items()):
        if os.path.exists(staged):
            if os.path.exists(original):
                logger.warning(f"  Not returning {staged}: {original} exists again; left in staging")
                continue
            os.makedirs(os.path.dirname(original), exist_ok=True)
            shutil.move(staged, original)
            returned += 1
        manifest.pop(staged)
    if manifest:
        _save_manifest(root, manifest)
    elif os.path.exists(os.path.join(root, MANIFEST)):
        os.remove(os.path.join(root, MANIFEST))
    if os.path.isdir(root):
        for name in os.listdir(root):
            batch = os.path.join(root, name)
            if os.path.isdir(batch) and not os.listdir(batch):
                os.rmdir(batch)
    return returned


def _wait_for_scan(section, timeout: int = SCAN_TIMEOUT) -> bool:
    """Wait until Plex has started and finished scanning the section."""
    time.sleep(5)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            section.reload()
            if not getattr(section, 'refreshing', False):
                return True
        except Exception as exc:
            logger.debug(f"  waiting for Plex scan: {exc}")
        time.sleep(5)
    logger.warning(f"  Plex was still scanning after {timeout}s")
    return False


def _gone(server, key) -> bool:
    try:
        server.fetchItem(int(key))
        return False
    except Exception:
        return True


# ── what a re-created item would lose ──────────────────────────────────────
#
# A re-created local track is a new Plex item: every account's rating, play
# count and playlist entries for the old one are gone, and the album shows up
# as new in Recently Added. All of it is captured first and put back after.

def _chunks(items: List[str], size: int = 100):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def admin_identities(server) -> Set[str]:
    """Every name the admin goes by, casefolded. The server reports the admin
    by email (myPlexUsername), while the user mapping uses the Plex username
    ("alice"), so the account's username, title and email and the
    DISCORD_TO_PLEX_MAPPING_ADMIN entry all count."""
    names = {getattr(server, 'myPlexUsername', '') or ''}
    try:
        import plex_auth
        account = plex_auth.admin_account()
        names |= {getattr(account, key, '') or '' for key in ('username', 'title', 'email')}
    except Exception as exc:
        logger.debug(f"  could not read the admin account: {exc}")
    try:
        import users
        _, plex_admin = users.parse_admin_override(os.environ.get('DISCORD_TO_PLEX_MAPPING_ADMIN'))
        names.add(plex_admin or '')
    except Exception:
        pass
    return {n.strip().casefold() for n in names if n and n.strip()}


def accounts_for(server) -> List[Tuple[str, object]]:
    """(name, PlexServer) for the admin and every Home user in the Wizarr
    mapping: ratings and playlists are kept per account."""
    found = [('admin', server)]
    try:
        import plex_auth
        import users
        from plexapi.server import PlexServer
        admin_names = admin_identities(server)
        url = getattr(server, '_baseurl', None) or os.environ.get('PLEX_URL', '')
        for name in users.plex_usernames(users.load_wizarr_mapping() or {}):
            if not name or name.casefold() in admin_names:
                continue
            token = plex_auth.home_user_token(url, name)
            if token:
                found.append((name, PlexServer(url, token)))
    except Exception as exc:
        logger.warning(f"  Re-file: Home users unreachable ({exc}); only the admin's history is kept")
    return found


def _fetch(server, keys: Iterable[str]) -> List[object]:
    items: List[object] = []
    for chunk in _chunks([str(k) for k in keys]):
        items.extend(server.fetchItems('/library/metadata/' + ','.join(chunk)))
    return items


def capture_history(accounts: List[Tuple[str, object]], track_keys: Iterable[str]) -> Dict[str, Dict[str, dict]]:
    """{account: {'ratings': {path: rating}}}: what each account rated these songs."""
    keys = {str(k) for k in track_keys}
    history: Dict[str, Dict[str, dict]] = {}
    for name, server in accounts:
        ratings: Dict[str, float] = {}
        try:
            for track in _fetch(server, keys):
                if getattr(track, 'userRating', None):
                    for path in _track_paths(track):
                        ratings[path] = float(track.userRating)
        except Exception as exc:
            logger.warning(f"  Re-file: could not read {name}'s ratings: {exc}")
        history[name] = {'ratings': ratings}
    return history


def restore_history(accounts: List[Tuple[str, object]], history: Dict[str, Dict[str, dict]],
                    new_keys: Dict[str, str]) -> Dict[str, int]:
    """Put each account's ratings back on the re-created tracks."""
    done = {'ratings': 0}
    for name, server in accounts:
        ratings = (history.get(name) or {}).get('ratings', {})
        wanted = {path: key for path, key in new_keys.items() if ratings.get(path)}
        if not wanted:
            continue
        try:
            by_path = {p: t for t in _fetch(server, set(wanted.values())) for p in _track_paths(t)}
        except Exception as exc:
            logger.warning(f"  Re-file: could not restore {name}'s ratings: {exc}")
            continue
        for path, track in by_path.items():
            rating = ratings.get(path)
            try:
                if rating and getattr(track, 'userRating', None) != rating:
                    track.rate(rating)
                    done['ratings'] += 1
            except Exception as exc:
                logger.debug(f"  could not restore {name}'s rating of {path}: {exc}")
    return done


def _restore_added_dates(server, albums: List['Misfiled'], new_keys: Dict[str, str]) -> None:
    """Keep re-filed albums out of Recently Added: give the new items the old
    albums' and tracks' added dates."""
    try:
        by_path = {p: t for t in _fetch(server, set(new_keys.values())) for p in _track_paths(t)}
    except Exception as exc:
        logger.debug(f"  could not read re-created tracks: {exc}")
        return
    for m in albums:
        old_added = {p: getattr(t, 'addedAt', None) for t in m.tracks for p in _track_paths(t)}
        new_albums = set()
        for path, added in old_added.items():
            track = by_path.get(path)
            if track is None or added is None:
                continue
            try:
                track.editAddedAt(added)
                new_albums.add(str(getattr(track, 'parentRatingKey', '')))
            except Exception as exc:
                logger.debug(f"  could not keep added date of {path}: {exc}")
        album_added = getattr(m.album, 'addedAt', None) or min((a for a in old_added.values() if a), default=None)
        for key in new_albums - {''}:
            try:
                if album_added:
                    server.fetchItem(int(key)).editAddedAt(album_added)
            except Exception as exc:
                logger.debug(f"  could not keep added date of album {key}: {exc}")


def _songs_of(section, album_key) -> Dict[str, object]:
    """{path: track} of the songs Plex shows in the album."""
    return {path: track for track in section.searchTracks()
            if str(getattr(track, 'parentRatingKey', '')) == str(album_key) for path in _track_paths(track)}


def refile(section, albums: Iterable[Misfiled], root: Optional[str] = None,
           accounts: Optional[List[Tuple[str, object]]] = None, unmatch: bool = False) -> Dict[str, object]:
    """Make Plex re-create these albums from their tags. Returns
    {'refiled': [(label, new artist)], 'failed': [(label, why)], 'restored': {...}}.
    With `unmatch`, the albums the songs leave lose their online match while
    the songs are out; the songs that stay keep their ratings."""
    from paths import host_to_container
    albums = [m for m in albums if m.paths]
    report: Dict[str, object] = {'refiled': [], 'failed': [], 'restored': {}}
    if not albums:
        return report
    root = root or stage_root()
    restore_staged(root)
    _prepare_stage(root)
    server = getattr(section, '_server', None)
    accounts = accounts if accounts is not None else (accounts_for(server) if server is not None else [])
    moving = {p for m in albums for p in m.paths}
    staying = {p: t for m in albums for p, t in _songs_of(section, m.album.ratingKey).items()
               if p not in moving} if unmatch else {}
    history = capture_history(accounts, [str(t.ratingKey) for m in albums for t in m.tracks]
                              + [str(t.ratingKey) for t in staying.values()])

    import playlist_keeper
    for m in albums:
        for path in m.paths:
            playlist_keeper.note_recreated(path)       # back in its playlists, in its place
    manifest = _load_manifest(root)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    try:
        for i, m in enumerate(albums):
            for j, path in enumerate(m.paths):
                if not os.path.exists(path):
                    continue
                staged = os.path.join(root, stamp, f'{i:04d}-{j:03d}-{os.path.basename(path)}')
                os.makedirs(os.path.dirname(staged), exist_ok=True)
                shutil.move(path, staged)
                manifest[staged] = path
                _save_manifest(root, manifest)
        logger.info(f"  Re-file: {len(manifest)} file(s) of {len(albums)} album(s) staged; rescanning Plex")
        section.update()
        _wait_for_scan(section)
        section.emptyTrash()
        _wait_for_scan(section)
        for m in albums:
            # A mixed album stays, with the songs that belong to it.
            old = [t.ratingKey for t in m.tracks] if m.verdict in (MIXED, SHARED) else [m.album.ratingKey]
            if server is not None and not all(_gone(server, key) for key in old):
                report['failed'].append((m.label, 'Plex kept the old album after the rescan'))
        if unmatch and server is not None:
            for m in albums:
                server.fetchItem(int(m.album.ratingKey)).unmatch()
                logger.info(f"  Re-file: removed the online match of {getattr(m.album, 'title', '')!r}")
            _wait_for_scan(section)
    finally:
        returned = restore_staged(root)
        logger.info(f"  Re-file: {returned} file(s) returned; rescanning Plex")
        section.update()
        _wait_for_scan(section)

    paths = {p for m in albums for p in m.paths}
    new_tracks: Dict[str, object] = {}
    for track in section.searchTracks():
        for path in _track_paths(track):
            if host_to_container(path) in paths:
                new_tracks[host_to_container(path)] = track
    new_keys = {p: str(t.ratingKey) for p, t in new_tracks.items()}
    report['restored'] = restore_history(accounts, history,
                                         {**{p: str(t.ratingKey) for p, t in staying.items()}, **new_keys})
    if server is not None:
        _restore_added_dates(server, albums, new_keys)
    failed = {label for label, _ in report['failed']}
    rejoined: List[Misfiled] = []
    for m in albums:
        if m.label in failed:
            continue
        back = [p for p in m.paths if p in new_tracks
                and str(getattr(new_tracks[p], 'parentRatingKey', '')) == str(m.album.ratingKey)]
        now = next((new_tracks[p] for p in m.paths if p in new_tracks), None)
        if m.verdict == MIXED and back:
            if unmatch:
                report['failed'].append((m.label, 'Plex put the songs back in that album'))
            else:
                rejoined.append(Misfiled(m.album, [new_tracks[p] for p in back], m.plex_artist, m.tagged_artist,
                                         verdict=MIXED, paths=back))
        elif now is None:
            report['failed'].append((m.label, 'not back in Plex yet'))
        else:
            report['refiled'].append((m.label, getattr(now, 'grandparentTitle', '?')))
    if rejoined:
        logger.info(f"  Re-file: Plex put the songs of {len(rejoined)} album(s) back; trying without its online match")
        second = refile(section, rejoined, root, accounts, unmatch=True)
        report['refiled'] += second['refiled']
        report['failed'] += second['failed']
        for what, count in (second['restored'] or {}).items():
            report['restored'][what] = report['restored'].get(what, 0) + count
    note_tried(albums)
    return report


def _add_report(report: Dict[str, object], more: Dict[str, object]) -> None:
    report['refiled'] += more['refiled']
    report['failed'] += more['failed']
    for what, count in (more.get('restored') or {}).items():
        report['restored'][what] = report['restored'].get(what, 0) + count


def catalogue_name(server, entry) -> str:
    """The name Plex's own catalogue gives the artist an entry is matched to
    ('' for an entry matched to nothing, or when the catalogue can't be asked)."""
    guid = str(getattr(entry, 'guid', '') or '')
    if not guid.startswith('plex://artist/'):
        return ''
    try:
        import requests
        answer = requests.get(f"https://metadata.provider.plex.tv/library/metadata/{guid.rsplit('/', 1)[1]}",
                              headers={'X-Plex-Token': getattr(server, '_token', '') or '',
                                       'Accept': 'application/json'}, timeout=20)
        return str(answer.json()['MediaContainer']['Metadata'][0].get('title') or '')
    except Exception as exc:
        logger.debug(f"  Plex's catalogue not asked about {guid}: {exc}")
        return ''


def _refresh_name(server, key: str, done: Callable[[str], bool]) -> str:
    """Have Plex refresh an artist entry, which names it after the artist it is
    matched to; the new name once `done(name)`, else ''. Plex doesn't always act
    on a refresh: the entry then gets the name from Plex's catalogue."""
    server.fetchItem(int(key)).refresh()
    for _ in range(45):
        time.sleep(2)
        title = getattr(server.fetchItem(int(key)), 'title', '') or ''
        if done(title):
            return title
    entry = server.fetchItem(int(key))
    name = catalogue_name(server, entry)
    if name and done(name):
        entry.editTitle(name)
        return name
    return ''


def separate_artists(section, entries: Iterable[SharedEntry], root: Optional[str] = None,
                     accounts: Optional[List[Tuple[str, object]]] = None,
                     read_tags: Callable[[str], Dict[str, str]] = file_artists) -> Dict[str, object]:
    """Give the two artists of each shared entry an entry of their own, and the
    one that stays its own name. Returns a report like refile's."""
    entries = list(entries)
    report: Dict[str, object] = {'refiled': [], 'failed': [], 'restored': {}}
    if not entries:
        return report

    def songs_in() -> Dict[str, str]:
        return {p: str(getattr(t, 'grandparentRatingKey', '')) for t in section.searchTracks() for p in _track_paths(t)}

    _add_report(report, refile(section, [m for e in entries for m in e.first], root, accounts))
    now = songs_in()
    back = [e for e in entries if any(now.get(p) == e.key for m in e.first for p in m.paths)]
    if back:
        logger.info(f"  Re-file: {len(back)} artist entr{'y is' if len(back) == 1 else 'ies are'} of the songs that "
                    "came back; the other artist's songs leave")
        came_back = {m.label for e in back for m in e.first}
        report['refiled'] = [r for r in report['refiled'] if r[0] not in came_back]
        _add_report(report, refile(section, [m for e in back for m in e.second], root, accounts))
        now = songs_in()
    server = getattr(section, '_server', None)
    for e in entries:
        left = [p for p in e.paths if now.get(p) == e.key and os.path.exists(p)]
        if server is None or not left:
            continue
        tags = read_tags(left[0])
        owner = tags.get('albumartist') or tags.get('artist') or ''
        if len({fold((lambda t: t.get('albumartist') or t.get('artist') or '')(read_tags(p))) for p in left}) > 1:
            report['failed'].append((f"artist entry {e.name!r}", 'Plex put both artists in it again'))
            renamed = _refresh_name(server, e.key, lambda title: title != e.name)
            if renamed:
                report['refiled'].append((f"artist entry {e.name!r}", renamed))
            continue
        if classify(getattr(server.fetchItem(int(e.key)), 'title', ''), tags) is None:
            continue
        renamed = _refresh_name(server, e.key, lambda title: classify(title, tags) is None)
        if renamed:
            report['refiled'].append((f"artist entry {e.name!r}", renamed))
        else:
            report['failed'].append((f"artist entry {e.name!r}", f'Plex did not rename it to {owner}'))
    note_tried([m for e in entries for m in e.first + e.second])
    return report
