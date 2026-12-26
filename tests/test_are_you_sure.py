""""Are You Sure?": only a listener whose stars and listening disagree again and again."""
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import are_you_sure as ays

DAY = 86400.0
RATED = datetime(2026, 12, 1).timestamp()


def song(key, stars, title=None, rated=RATED):
    return SimpleNamespace(ratingKey=key, title=title or f'Song {key}', originalTitle=None, grandparentTitle='Sora Vale',
                           userRating=stars * 2, lastRatedAt=datetime.fromtimestamp(rated))


def plays(key, outcome, n, days=4, start=RATED + DAY, title=None):
    return [(key, 'Sora Vale', title or f'Song {key}', outcome, start + (i % days) * DAY + i) for i in range(n)]


def test_loved_but_always_skipped_and_hated_but_heard_through_are_doubtful():
    found = ays.doubts([song(1, 5), song(2, 1)], plays(1, 'skipped', 9) + plays(1, 'finished', 1) + plays(2, 'finished', 8))
    assert [(d.track.ratingKey, d.plays, d.against) for d in found] == [(1, 10, 9), (2, 8, 8)]
    assert 'rated 5★, skipped 9 of 10 times since' in found[0].why


def test_it_takes_many_plays_on_several_days_and_nearly_all_of_them():
    rated = [song(1, 5), song(2, 5), song(3, 5), song(4, 3)]
    listens = (plays(1, 'skipped', 7)                                     # too few plays
               + plays(2, 'skipped', 9, days=2)                           # all in two days
               + plays(3, 'skipped', 7) + plays(3, 'finished', 3)         # 70 %: not nearly all
               + plays(4, 'skipped', 20))                                 # 3★ says nothing either way
    assert ays.doubts(rated, listens) == []


def test_only_plays_since_the_rating_count():
    re_rated = song(1, 5, rated=RATED + 10 * DAY)
    assert ays.doubts([re_rated], plays(1, 'skipped', 10)) == []


def test_a_song_plex_re_added_is_found_by_its_name():
    assert len(ays.doubts([song(99, 5, title='Harbor')], plays(1, 'skipped', 9, title='Harbor'))) == 1


class Playlist(SimpleNamespace):
    playlistType, smart = 'audio', False

    def items(self):
        return list(self.songs)

    def addItems(self, items):
        self.songs += list(items)

    def removeItems(self, items):
        self.songs = [s for s in self.songs if s not in items]

    def delete(self):
        self.deleted = True

    def editSummary(self, text):
        self.summary = text


def _refresh(monkeypatch, rated, listens, lists):
    import taste
    monkeypatch.setattr(ays, '_listens', lambda accounts, user: listens)
    monkeypatch.setattr(taste, 'account_ids', lambda *a: {1})
    section = SimpleNamespace(search=lambda **kw: rated)

    def create(title, items):
        made = Playlist(title=title, songs=list(items), summary='', deleted=False)
        lists.append(made)
        return made
    server = SimpleNamespace(library=SimpleNamespace(section=lambda name: section),
                             playlists=lambda: [p for p in lists if not p.deleted], createPlaylist=create)
    return ays.refresh(None, server, 'ann', True, 'Music')


def test_the_playlist_waits_for_several_songs_then_keeps_them_until_resolved(monkeypatch):
    lists = []
    two = [song(1, 5), song(2, 5)]
    assert _refresh(monkeypatch, two, plays(1, 'skipped', 9) + plays(2, 'skipped', 9), lists) == 0 and lists == []
    three = two + [song(3, 1)]
    listens = plays(1, 'skipped', 9) + plays(2, 'skipped', 9) + plays(3, 'finished', 9)
    assert _refresh(monkeypatch, three, listens, lists) == 3
    made = lists[0]
    assert made.title == 'Are You Sure?' and made.summary.startswith('MusicAI · Your stars and your listening disagree')
    re_rated = [song(1, 4, rated=RATED + 30 * DAY), song(2, 5), song(3, 1)]
    assert _refresh(monkeypatch, re_rated, listens, lists) == 2                     # still there with two
    assert [s.ratingKey for s in made.songs] == [2, 3]
    assert _refresh(monkeypatch, [song(2, 3), song(3, 3)], listens, lists) == 0 and made.deleted


def test_its_songs_are_not_taken_for_the_listener_s_own_choice():
    import taste
    assert 'Are You Sure?' in taste.automatic_playlists()
