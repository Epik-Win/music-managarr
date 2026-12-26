"""AI playlists: a listener describes a playlist in their own words and the
local AI fills it from the library (`/ai_playlist` in Discord).

The AI never names a song of its own. Asked for songs outright, a model
answers with songs the library doesn't have, or with real songs given to
the wrong artist. So it works from the library's own lists instead:

1. It reads the request into filters: the years it asks for, and the
   countries it is about, chosen from the countries the library's artists
   come from. The code keeps only the songs of albums from those years and
   the artists of those countries (or, for a language with its own script,
   the artists whose names or song titles are written in it). A model asked
   for "Arabic" or "the 2000s" from a list of a thousand artists fills the
   playlist with whatever is popular; filtered lists leave it nothing else.
   For a theme, holiday or occasion ("Christmas", "Halloween", "a wedding")
   it also gives the words such songs and albums are titled with; the songs
   whose title or album has one of them, across the whole library, are the
   ones offered, and step 2 is skipped (a Christmas album hides among any
   artist's records, and no artist list says "Christmas").
2. It chooses the artists that fit, by their numbers in the list of those
   artists (with their genres, countries and how many songs they have here).
3. It chooses the songs, by their numbers in those artists' own song lists,
   in the order they should play.

Every number is checked against the lists, so every song in the playlist is
one the library has. Asked for in a user's own requests thread, the playlist
is made on their Plex account from their own taste (listener_taste): the songs
they like first, without the ones they dislike (rated low, skipped, or in an
AI playlist they deleted, see ai_playlist_memory), and the AI is told the
kinds of music and the artists they like and the AI playlists they deleted;
asked for
in the requests channel, where everyone sees it, it is made once from what
all the users like most and saved on every user's account, each copy
without the songs its owner rated 1★. Asking again with the same words
replaces that playlist.

AI_PLAYLIST_API_KEY and AI_PLAYLIST_MODEL choose the AI connection (by
default the LOCAL_AI_* settings). The lists are long, so the model needs a
large context: with an OpenAI-compatible proxy such as LiteLLM, a key of
its own lets the proxy send these requests to a large model.
"""
import json
import logging
import os
import re
from collections import Counter
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import requests

logger = logging.getLogger('musicai.ai_playlist')


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


DEFAULT_SONGS = max(5, _env_int('AI_PLAYLIST_SONGS', 25))
MAX_SONGS = max(DEFAULT_SONGS, _env_int('AI_PLAYLIST_MAX_SONGS', 50))
MAX_ARTISTS = max(3, _env_int('AI_PLAYLIST_ARTISTS', 12))
SONGS_PER_ARTIST_LISTED = max(10, _env_int('AI_PLAYLIST_ARTIST_SONGS', 60))
PREFIX = os.environ.get('AI_PLAYLIST_PREFIX', 'AI: ')
TITLE_LENGTH = 60
DISLIKED_RATING = 2                 # Plex ratings are 0–10: 2 is 1★
LIKED_RATING = 6                    # 3★: a song rated this well stays in, whatever else
MIN_SONGS = 3
TIMEOUT = max(30, _env_int('AI_PLAYLIST_TIMEOUT', 300))
THEME_SONGS_LISTED = max(50, _env_int('AI_PLAYLIST_THEME_SONGS', 400))   # songs a theme offers at most
# Longest answer asked for: a list of numbers or words is short, and a model
# that starts repeating itself would otherwise write until it runs out of
# room, holding the AI server for everyone meanwhile.
MAX_ANSWER_TOKENS = max(200, _env_int('AI_PLAYLIST_MAX_TOKENS', 1000))
MAX_WORDS = 30


class Artist:
    """One artist of the library, with their songs the listener hasn't rated 1★."""

    def __init__(self, name: str, genres: Sequence[str] = (), countries: Sequence[str] = ()):
        self.name = name
        self.genres = list(genres)
        self.countries = list(countries)
        self.tracks: List[object] = []
        self.years: Dict[object, int] = {}        # a song's ratingKey → its album's year


# -- the library ----------------------------------------------------------------

def _tags(item, attr: str) -> List[str]:
    return [t.tag for t in (getattr(item, attr, None) or []) if getattr(t, 'tag', None)]


def _artist_of(track) -> str:
    return (getattr(track, 'grandparentTitle', None) or getattr(track, 'originalTitle', None) or '').strip()


def _liking(track) -> Tuple[float, float]:
    return (getattr(track, 'userRating', None) or 0, getattr(track, 'viewCount', None) or 0)


def catalogue(section, ranking: Optional[Dict[str, float]] = None, liking: Optional[Dict[str, float]] = None,
              dismissed: Iterable[str] = ()) -> List[Artist]:
    """The library's artists with their songs, as the listener's own
    connection sees them (their ratings and plays), leaving out songs rated
    1★. The artists they play most come first, and each artist's songs
    they rate and play most: a model leans on what a list shows first.

    With `liking` ({Plex key: how much this listener likes it}, their taste),
    that orders both, and the songs they dislike are left out too, as are the
    songs of AI playlists they deleted (`dismissed`) unless they rated them 3★
    or more. With `ranking` ({Plex key: how much everyone likes it}, for a
    playlist made for everyone) that comes first instead, and no one's 1★
    songs are left out here: each listener's are left out of their own copy."""
    dismissed = {str(k) for k in dismissed}
    tags: Dict[str, Tuple[List[str], List[str]]] = {}
    try:
        for artist in section.searchArtists():
            tags[artist.title.casefold()] = ((_tags(artist, 'genres') + _tags(artist, 'styles'))[:4],
                                             _tags(artist, 'countries')[:2])
    except Exception as exc:
        logger.debug(f"Could not read the artists' genres: {exc}")
    years: Dict[str, int] = {}
    try:
        years = {str(album.ratingKey): album.year for album in section.searchAlbums() if album.year}
    except Exception as exc:
        logger.debug(f"Could not read the albums' years: {exc}")
    artists: Dict[str, Artist] = {}
    for track in section.searchTracks():
        name = _artist_of(track)
        if not name or name.startswith('<') or not (track.title or '').strip():
            continue
        rating = getattr(track, 'userRating', None) or 0
        if ranking is None and 0 < rating <= DISLIKED_RATING:
            continue
        key = str(track.ratingKey)
        if liking is not None and rating < LIKED_RATING and (liking.get(key, 0.0) < 0 or key in dismissed):
            continue
        artist = artists.get(name.casefold())
        if artist is None:
            genres, countries = tags.get(name.casefold(), ((), ()))
            artist = artists[name.casefold()] = Artist(name, genres, countries)
        artist.tracks.append(track)
        year = years.get(str(getattr(track, 'parentRatingKey', '')))
        if year:
            artist.years[track.ratingKey] = year
    if ranking is not None:
        liked = lambda t: ranking.get(str(t.ratingKey), 0.0)
        for artist in artists.values():
            artist.tracks.sort(key=lambda t: -liked(t))
        return sorted(artists.values(), key=lambda a: (-sum(liked(t) for t in a.tracks), a.name.casefold()))
    if liking is not None:
        theirs = lambda t: liking.get(str(t.ratingKey), 0.0)
        for artist in artists.values():
            artist.tracks.sort(key=lambda t: (-theirs(t),) + tuple(-v for v in _liking(t)))
        return sorted(artists.values(), key=lambda a: (-sum(max(0.0, theirs(t)) for t in a.tracks),
                                                       -sum(getattr(t, 'viewCount', None) or 0 for t in a.tracks),
                                                       a.name.casefold()))
    for artist in artists.values():
        artist.tracks.sort(key=lambda t: tuple(-v for v in _liking(t)))
    plays = lambda a: sum(getattr(t, 'viewCount', None) or 0 for t in a.tracks)
    return sorted(artists.values(), key=lambda a: (-plays(a), a.name.casefold()))


def _user_folder(user: str, data_dir: str) -> Optional[str]:
    for name in os.listdir(data_dir) if os.path.isdir(data_dir) else ():
        if name.casefold() == (user or '').casefold() and os.path.isdir(os.path.join(data_dir, name)):
            return os.path.join(data_dir, name)
    return None


def listener_taste(user: str, data_dir: Optional[str] = None) -> Tuple[Optional[Dict[str, float]], str]:
    """({Plex key: how much the listener likes it}, a few lines on their taste
    for the AI): from the judgments and the taste summary their cycles stored
    (taste.py), and the AI playlists they deleted. (None, '') when nothing is
    known of them yet."""
    import sqlite3
    import ai_playlist_memory
    folder = _user_folder(user, data_dir or os.environ.get('DATA_DIR', '/app/data'))
    liking: Optional[Dict[str, float]] = None
    lines = []
    if folder:
        try:
            conn = sqlite3.connect(os.path.join(folder, 'music_ai.db'))
            liking = {str(k).rsplit('/', 1)[-1]: float(v) for k, v in
                      conn.execute('SELECT track_id, liking FROM track_scores WHERE liking IS NOT NULL')}
            conn.close()
        except Exception as exc:
            logger.debug(f"{user}'s judgments not read: {exc}")
        try:
            with open(os.path.join(folder, 'taste.json'), encoding='utf-8') as fh:
                summary = json.load(fh)
            groups = [f"{g['group']} {round(100 * g['share'])}% ({', '.join(g.get('top_artists', [])[:3])})"
                      for g in summary.get('groups') or [] if g.get('group')]
            if groups:
                lines.append('The kinds of music this listener likes: ' + '; '.join(groups) + '.')
            if summary.get('favourite_artists'):
                lines.append('Their favourite artists: ' + ', '.join(summary['favourite_artists'][:10]) + '.')
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.debug(f"{user}'s taste summary not read: {exc}")
    gone = ai_playlist_memory.deleted_requests(user)
    if gone:
        lines.append('AI playlists they deleted, because they did not suit them: ' + '; '.join(
            f'"{words}"' + (f" ({', '.join(artists[:4])})" if artists else '') for words, artists in gone) + '.')
    return (liking or None), '\n'.join(lines)


def everyones_liking(data_dir: Optional[str] = None) -> Dict[str, float]:
    """{Plex key: the sum of every user's liking of the song}, from the
    judgments their cycles stored (track_scores.score, see taste.py)."""
    import glob
    import sqlite3
    total: Dict[str, float] = {}
    for db in glob.glob(os.path.join(data_dir or os.environ.get('DATA_DIR', '/app/data'), '*', 'music_ai.db')):
        try:
            conn = sqlite3.connect(db)
            for key, score in conn.execute('SELECT track_id, score FROM track_scores WHERE score > 0'):
                rating_key = str(key).rsplit('/', 1)[-1]
                total[rating_key] = total.get(rating_key, 0.0) + float(score)
            conn.close()
        except Exception as exc:
            logger.debug(f"Likings not read from {db}: {exc}")
    return total


# -- what the request asks for -----------------------------------------------

# Languages written in a script of their own: an artist with no country in
# Plex still counts when their names or titles are written in it.
SCRIPTS = {
    'arabic': r'[\u0600-\u06FF\u0750-\u077F]', 'persian': r'[\u0600-\u06FF]', 'urdu': r'[\u0600-\u06FF]',
    'hebrew': r'[\u0590-\u05FF]', 'russian': r'[\u0400-\u04FF]', 'ukrainian': r'[\u0400-\u04FF]',
    'greek': r'[\u0370-\u03FF]', 'hindi': r'[\u0900-\u097F]', 'korean': r'[\uAC00-\uD7AF]',
    'japanese': r'[\u3040-\u30FF]', 'chinese': r'[\u4E00-\u9FFF]', 'thai': r'[\u0E00-\u0E7F]',
    'armenian': r'[\u0530-\u058F]', 'georgian': r'[\u10A0-\u10FF]',
}


class Wish:
    """The filters a request sets: album years, artists' countries, a language,
    and for a theme the words its songs' or albums' titles hold."""

    def __init__(self, from_year: Optional[int] = None, to_year: Optional[int] = None,
                 countries: Sequence[str] = (), language: Optional[str] = None, words: Sequence[str] = ()):
        self.from_year, self.to_year = from_year, to_year
        self.countries = {c.casefold() for c in countries}
        self.language = (language or '').strip().casefold() or None
        self.words = [w.casefold() for w in words]
        self._theme = (re.compile('|'.join(rf'(?<!\w){re.escape(w)}(?!\w)' for w in self.words), re.IGNORECASE)
                       if self.words else None)

    def on_theme(self, track) -> bool:
        """The song's title or its album's has one of the theme's words."""
        if self._theme is None:
            return False
        return bool(self._theme.search(getattr(track, 'title', '') or '')
                    or self._theme.search(getattr(track, 'parentTitle', '') or ''))

    def year_ok(self, year: Optional[int]) -> bool:
        if self.from_year is None and self.to_year is None:
            return True
        return bool(year) and (self.from_year or 0) <= year <= (self.to_year or 9999)

    def place_ok(self, artist: 'Artist') -> bool:
        if not self.countries and not self.language:
            return True
        if self.countries & {c.casefold() for c in artist.countries}:
            return True
        script = SCRIPTS.get(self.language or '')
        if script:
            texts = [artist.name] + [getattr(t, 'title', '') or '' for t in artist.tracks]
            return any(re.search(script, text) for text in texts)
        return False

    def describe(self) -> str:
        parts = []
        if self.from_year or self.to_year:
            parts.append(f"from {self.from_year or '…'} to {self.to_year or '…'}")
        if self.countries:
            parts.append('from ' + ', '.join(sorted(self.countries)))
        if self.language:
            parts.append(f"in {self.language}")
        if self.words:
            parts.append('titled ' + '/'.join(self.words[:8]) + ('…' if len(self.words) > 8 else ''))
        return ', '.join(parts)


def _year(value) -> Optional[int]:
    try:
        year = int(value)
    except (TypeError, ValueError):
        return None
    return year if 1900 <= year <= 2100 else None


def read_wish(description: str, countries: Sequence[str]) -> Wish:
    """The request's filters, read by the AI; countries only from `countries`
    (those of the library's artists), years only as plain years."""
    reply = ask(SYSTEM, (
        f'A listener asked for this playlist: "{description}"\n\n'
        'Countries the artists of their library come from: ' + '; '.join(countries) + '\n\n'
        'Read the request into filters. from_year and to_year: the years it asks for, only if it names '
        'a decade, year or era ("2000s" is 2000 to 2009), else null. countries: only if it asks for music '
        'of a region, people or language, every country from the list above that is in that region or '
        'where that language is mainly spoken, else []. '
        'language: only if it asks for songs in a language, or of a people or culture named after its '
        'language ("Arabic", "French", "Korean"), that language in English, else null. '
        'words: only if it asks for a theme, holiday, season, occasion or topic (Christmas, Halloween, a '
        'wedding, summer, rain), the words or short phrases songs and albums about it are titled with, in '
        'English and in the other languages of the countries above, at most 30 (Christmas: christmas, '
        'xmas, santa, noel, navidad, jingle, sleigh, mistletoe, snow, reindeer …), else []. A genre, mood, '
        'decade or artist is not a theme. '
        'Reply {"from_year": null, "to_year": null, "countries": [], "language": null, "words": []}.'),
        temperature=0.0)
    reply = reply or {}
    known = {c.casefold(): c for c in countries}
    chosen = [known[str(c).casefold()] for c in reply.get('countries') or [] if str(c).casefold() in known]
    language = reply.get('language') if isinstance(reply.get('language'), str) else None
    words = []
    for word in reply.get('words') if isinstance(reply.get('words'), list) else []:
        word = ' '.join(str(word).split()) if isinstance(word, str) else ''
        if 3 <= len(word) <= 40 and word.casefold() not in words:
            words.append(word.casefold())
    return Wish(_year(reply.get('from_year')), _year(reply.get('to_year')), chosen, language, words[:MAX_WORDS])


def narrowed(artists: Sequence[Artist], wish: Wish) -> List[Artist]:
    """The artists and songs the request's filters leave."""
    out = []
    for artist in artists:
        if not wish.place_ok(artist):
            continue
        kept = Artist(artist.name, artist.genres, artist.countries)
        kept.years = artist.years
        kept.tracks = [t for t in artist.tracks if wish.year_ok(artist.years.get(t.ratingKey))]
        if kept.tracks:
            out.append(kept)
    return out


def themed(artists: Sequence[Artist], wish: Wish) -> List[Artist]:
    """The artists with only their songs on the request's theme, the most such
    songs first, at most THEME_SONGS_LISTED songs in all."""
    out, total = [], 0
    for artist in artists:
        on = [t for t in artist.tracks if wish.on_theme(t)]
        if on:
            kept = Artist(artist.name, artist.genres, artist.countries)
            kept.years, kept.tracks = artist.years, on
            out.append(kept)
    out.sort(key=lambda a: -len(a.tracks))
    for artist in out:
        artist.tracks = artist.tracks[:max(0, THEME_SONGS_LISTED - total)]
        total += len(artist.tracks)
    return [a for a in out if a.tracks]


# -- the AI ---------------------------------------------------------------------

def _connection() -> Tuple[str, str, str]:
    base = (os.environ.get('LOCAL_AI_API_BASE') or '').strip().rstrip('/')
    key = (os.environ.get('AI_PLAYLIST_API_KEY') or os.environ.get('LOCAL_AI_API_KEY') or '').strip()
    model = (os.environ.get('AI_PLAYLIST_MODEL') or os.environ.get('LOCAL_AI_MODEL') or '').strip()
    return base, key, model


def ask(system: str, prompt: str, temperature: float = 0.4) -> Optional[dict]:
    """One chat completion whose reply is a JSON object, or None."""
    base, key, model = _connection()
    if not base or not model:
        logger.warning("AI playlists need LOCAL_AI_API_BASE and a model")
        return None
    try:
        resp = requests.post(
            f'{base}/chat/completions',
            headers={'Authorization': f'Bearer {key}'} if key else {},
            json={'model': model, 'temperature': temperature, 'max_tokens': MAX_ANSWER_TOKENS,
                  'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}]},
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        text = resp.json()['choices'][0]['message']['content'] or ''
    except Exception as exc:
        logger.warning(f"AI playlist request failed: {exc}")
        return None
    match = re.search(r'\{.*\}', text, re.DOTALL)
    try:
        reply = json.loads(match.group(0)) if match else None
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        logger.info(f"AI playlist reply was not a JSON object: {text[:200]!r}")
        return None
    return reply


def _numbers(values, limit: int) -> List[int]:
    """The distinct whole numbers in a reply's list, in order."""
    out: List[int] = []
    for value in values if isinstance(values, list) else []:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if 0 < number <= limit and number not in out:
            out.append(number)
    return out


SYSTEM = ("You are a DJ who builds playlists from one listener's own music library. You may only "
          "choose from the numbered lists you are given, by their numbers. Reply with one JSON object only.")


def _taste_part(brief: str) -> str:
    return (f'{brief}\nFit the request first; where it leaves room (a mood, an occasion, an activity), choose '
            'the kinds of music and the artists this listener likes, and nothing like the playlists they '
            'deleted.\n\n') if brief else ''


def choose_artists(description: str, artists: Sequence[Artist], size: int, brief: str = '') -> List[Artist]:
    lines = []
    for i, a in enumerate(artists, 1):
        genres = f" — {', '.join(a.genres)}" if a.genres else ''
        countries = f" [{', '.join(a.countries)}]" if a.countries else ''
        lines.append(f"{i}. {a.name}{genres}{countries} ({len(a.tracks)} songs)")
    reply = ask(SYSTEM, (
        f'The listener asked for a playlist of about {size} songs: "{description}"\n\n'
        + _taste_part(brief) +
        f'The artists in the library:\n' + '\n'.join(lines) + '\n\n'
        f'Choose the artists (at most {MAX_ARTISTS}) whose songs can make this playlist, best first, '
        'from anywhere in the list (it starts with the ones this listener likes most). '
        + RULES + 'If the listener named artists, choose those that are listed. '
        'Reply {"artists": [numbers from the list]}.'))
    return [artists[n - 1] for n in _numbers((reply or {}).get('artists'), len(artists))][:MAX_ARTISTS]


def _song_line(number: int, track, year: Optional[int] = None, genres: Sequence[str] = ()) -> str:
    album = getattr(track, 'parentTitle', None) or ''
    year = year or getattr(track, 'parentYear', None) or getattr(track, 'year', None)
    extra = ' · '.join(str(v) for v in (year, album) if v)
    return (f"{number}. {_artist_of(track)} — {track.title}" + (f" ({extra})" if extra else '')
            + (f" [{', '.join(genres[:2])}]" if genres else ''))


RULES = ("Respect everything the listener asked: a decade or year (use the years shown, which are the "
         "album's; a compilation's year can be later than the song's), a mood, a tempo, a language or "
         "region (the artists' countries are shown in brackets), an occasion. ")


def choose_songs(description: str, artists: Sequence[Artist], size: int, brief: str = '') -> List[object]:
    tracks: List[object] = []
    years: Dict[object, int] = {}
    genres: Dict[object, List[str]] = {}
    for artist in artists:
        listed = artist.tracks[:SONGS_PER_ARTIST_LISTED]
        tracks.extend(listed)
        years.update(artist.years)
        genres.update({t.ratingKey: artist.genres for t in listed})
    if not tracks:
        return []
    listing = '\n'.join(_song_line(i, t, years.get(t.ratingKey), genres.get(t.ratingKey, ()))
                         for i, t in enumerate(tracks, 1))

    chosen: List[object] = []
    for _round in range(2):          # a second round fills a playlist the first left short
        wanted = size - len(chosen)
        taken = ''
        if chosen:
            taken = ('Already in the playlist, do not choose again: '
                     + ', '.join(str(tracks.index(t) + 1) for t in chosen) + '. ')
        reply = ask(SYSTEM, (
            f'The listener asked for a playlist of {size} songs: "{description}"\n\n'
            + _taste_part(brief) +
            f'The songs of the artists that fit:\n{listing}\n\n'
            f'Choose {wanted} songs that fit what the listener asked, in the order they should play, '
            'mixing the artists. ' + RULES + taken +
            'Leave out songs that do not fit, even if that makes the playlist shorter. '
            'Reply {"songs": [numbers from the list]}.'))
        picked = [tracks[n - 1] for n in _numbers((reply or {}).get('songs'), len(tracks))]
        chosen = _capped(chosen + [t for t in picked if t not in chosen], size)
        if len(chosen) >= size or not picked:
            break
    return chosen[:size]


def confirm_theme(description: str, artists: Sequence[Artist]) -> List[object]:
    """The theme's songs the AI confirms are really about it (a yes or no for
    each, which a model answers far more steadily than it picks and orders):
    a title can share a word with the theme and be about something else."""
    tracks: List[object] = []
    years: Dict[object, int] = {}
    genres: Dict[object, List[str]] = {}
    for artist in artists:
        tracks.extend(artist.tracks)
        years.update(artist.years)
        genres.update({t.ratingKey: artist.genres for t in artist.tracks})
    if not tracks:
        return []
    listing = '\n'.join(_song_line(i, t, years.get(t.ratingKey), genres.get(t.ratingKey, ()))
                         for i, t in enumerate(tracks, 1))
    reply = ask(SYSTEM, (
        f'The listener asked for a playlist: "{description}"\n\n'
        f'These songs have a word of it in their title or album:\n{listing}\n\n'
        'Which of them really are songs for this playlist? A song that only shares a word with it is not '
        '(a rap song that mentions Santa is not a Christmas song, nor is a song about a town called Santa Cruz). '
        + RULES + 'Reply {"songs": [numbers of the songs that are]}.'), temperature=0.0)
    return [tracks[n - 1] for n in _numbers((reply or {}).get('songs'), len(tracks))]


def arranged(chosen: Sequence[object], size: int) -> List[object]:
    """The playlist in playing order: at most a third of a mixed playlist by
    one artist, and the artists taking turns, every one of them once a round
    (in the order the AI gave them), so a few big albums don't crowd out the
    artists with one fitting song; each artist's songs keep their order."""
    queues: Dict[str, List[object]] = {}
    for t in _capped(list(chosen), size):
        queues.setdefault(_artist_of(t).casefold(), []).append(t)
    order: List[object] = []
    while queues and len(order) < size:
        for name in list(queues):
            order.append(queues[name].pop(0))
            if not queues[name]:
                del queues[name]
            if len(order) >= size:
                break
    return order


def _capped(chosen: List[object], size: int) -> List[object]:
    """One artist may not take a mixed playlist: at most a third of it each,
    unless only one artist fits."""
    if len({_artist_of(t).casefold() for t in chosen}) <= 1:
        return chosen
    cap, per, kept = max(3, size // 3), Counter(), []
    for t in chosen:
        per[_artist_of(t).casefold()] += 1
        if per[_artist_of(t).casefold()] <= cap:
            kept.append(t)
    return kept


# -- the playlist ---------------------------------------------------------------

def playlist_title(description: str) -> str:
    words = ' '.join(description.split())
    if len(words) > TITLE_LENGTH:
        words = words[:TITLE_LENGTH].rsplit(' ', 1)[0] + '…'
    return f"{PREFIX}{words}"


def save(server, title: str, tracks: Sequence[object]):
    """The listener's playlist with these songs in order; an AI playlist of
    the same title is replaced."""
    for existing in server.playlists():
        if existing.title == title:
            existing.delete()
    import playlist_info
    playlist = server.createPlaylist(title, items=list(tracks))
    playlist_info.describe(playlist)
    return playlist


def choose(section, description: str, size: int, ranking: Optional[Dict[str, float]] = None,
           listener: str = '') -> Dict[str, object]:
    """The playlist's songs: {'ok', 'title', 'tracks', 'message'} (the message
    only when it failed). With `listener`, it is made from their taste."""
    title = playlist_title(description)
    if not description:
        return {'ok': False, 'title': title, 'tracks': [], 'message': 'Describe the playlist you want.'}
    liking, brief = listener_taste(listener) if listener else (None, '')
    if listener:
        import ai_playlist_memory
        artists = catalogue(section, ranking, liking, ai_playlist_memory.dismissed_songs(listener))
    else:
        artists = catalogue(section, ranking)
    if not artists:
        return {'ok': False, 'title': title, 'tracks': [], 'message': 'The library has no songs to choose from.'}
    countries = sorted({c for a in artists for c in a.countries})
    wish = read_wish(description, countries)
    pool = narrowed(artists, wish)
    logger.info(f"AI playlist '{title}': filters [{wish.describe() or 'none'}] leave "
                f"{len(pool)} of {len(artists)} artists")
    if not pool:
        return {'ok': False, 'title': title, 'tracks': [], 'message': (
            f"The library has no songs that fit that ({wish.describe()}).")}
    theme = themed(pool, wish) if wish.words else []
    songs: List[object] = []
    if sum(len(a.tracks) for a in theme) >= MIN_SONGS:
        confirmed = confirm_theme(description, theme)
        logger.info(f"AI playlist '{title}': {sum(len(a.tracks) for a in theme)} song(s) titled on the theme, "
                    f"{len(confirmed)} confirmed")
        songs = arranged(confirmed, size)
    if len(songs) < MIN_SONGS:
        chosen_artists = choose_artists(description, pool, size, brief)
        logger.info(f"AI playlist '{title}': artists {[a.name for a in chosen_artists][:15]}")
        songs = arranged(choose_songs(description, chosen_artists, size, brief), size) if chosen_artists else []
    if len(songs) < MIN_SONGS:
        return {'ok': False, 'title': title, 'tracks': [], 'message': (
            "The local AI couldn't find enough songs in the library for that. "
            "Try describing it another way, or name a genre, mood or artist.")}
    return {'ok': True, 'title': title, 'tracks': songs, 'message': ''}


def _size(size: Optional[int]) -> int:
    return max(MIN_SONGS, min(size or DEFAULT_SONGS, MAX_SONGS))


def _short(found: int, size: int) -> str:
    return f" The local AI found {found} that fit, not {size}." if found < size else ''


def make(server, section, description: str, size: Optional[int] = None, user: str = '') -> Dict[str, object]:
    """Build the playlist from the asker's taste (`user`, their Plex name) and
    save it on their account. Returns {'ok', 'title', 'songs': [(artist,
    title)], 'message'}; nothing is saved when the AI found too little."""
    import ai_playlist_memory
    size, description = _size(size), ' '.join((description or '').split())
    picked = choose(section, description, size, listener=user)
    if not picked['ok']:
        return {'ok': False, 'title': picked['title'], 'songs': [], 'message': picked['message']}
    songs, title = picked['tracks'], picked['title']
    save(server, title, songs)
    if user:
        ai_playlist_memory.remember(user, title, description, songs)
    logger.info(f"AI playlist '{title}': {len(songs)} song(s) saved")
    return {'ok': True, 'title': title, 'songs': [(_artist_of(t), t.title) for t in songs],
            'message': f"Made **{title}** with {len(songs)} songs from the library.{_short(len(songs), size)} "
                       "It's in your Plex and Plexamp playlists."}


def own_copy(server, tracks: Sequence[object]) -> List[object]:
    """The songs as this listener's connection sees them, in order, without
    the ones they rated 1★."""
    keys = [str(t.ratingKey) for t in tracks]
    try:
        theirs = {str(item.ratingKey): item for item in server.fetchItems(f"/library/metadata/{','.join(keys)}")}
    except Exception as exc:
        logger.debug(f"Songs not read as this listener: {exc}")
        theirs = {}
    out = []
    for key, track in zip(keys, tracks):
        item = theirs.get(key)
        if item is None:
            out.append(track)           # their rating unknown: the asker's says nothing of theirs
            continue
        rating = getattr(item, 'userRating', None) or 0
        if not 0 < rating <= DISLIKED_RATING:
            out.append(item)
    return out


def make_for_everyone(listeners: Dict[str, object], section, description: str,
                      size: Optional[int] = None) -> Dict[str, object]:
    """The playlist for everyone ({Plex user: their own connection, None when
    it can't be had}): chosen once, from what all of them like most, and saved
    on each one's account without the songs they rated 1★."""
    import ai_playlist_memory
    size, description = _size(size), ' '.join((description or '').split())
    picked = choose(section, description, size, ranking=everyones_liking())
    if not picked['ok']:
        return {'ok': False, 'title': picked['title'], 'songs': [], 'message': picked['message']}
    songs, title = picked['tracks'], picked['title']
    made, missed = [], []
    for user, server in listeners.items():
        try:
            if server is None:
                raise RuntimeError('no connection as them')
            copy = own_copy(server, songs)
            save(server, title, copy)
            ai_playlist_memory.remember(user, title, description, copy)
            made.append(user)
        except Exception as exc:
            logger.warning(f"AI playlist '{title}' not saved for {user}: {exc}")
            missed.append(user)
    logger.info(f"AI playlist '{title}': {len(songs)} song(s) saved for {len(made)} listener(s)"
                + (f", not for {', '.join(missed)}" if missed else ''))
    if not made:
        return {'ok': False, 'title': title, 'songs': [], 'message': "I couldn't reach anyone's Plex account; "
                                                                     "please try again later."}
    who = f"everyone ({len(made)} people)" if not missed else f"{len(made)} of {len(listeners)} people"
    return {'ok': True, 'title': title, 'songs': [(_artist_of(t), t.title) for t in songs], 'owners': made,
            'message': f"Made **{title}** for {who} with {len(songs)} songs from the library."
                       f"{_short(len(songs), size)} Each copy leaves out the songs its owner rated 1★."}
