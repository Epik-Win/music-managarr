import sqlite3
import time
from collections import Counter
from types import SimpleNamespace

import pytest

import taste

NOW = 1_800_000_000.0
DAY = 86400


def song(key, artist, title, plays=0, skips=0, rating=0, days_ago=None, added_days_ago=400, ref=None):
    return taste.Song(key=str(key), artist=artist, title=title, album_artist=artist, artist_ref=ref or f"a-{artist}",
                      plays=plays, skips=skips, rating=rating,
                      last_played=NOW - days_ago * DAY if days_ago is not None else 0.0,
                      added=NOW - added_days_ago * DAY)


def plays(key, artist, title, *days_ago):
    return [(str(key), NOW - d * DAY, artist, title) for d in days_ago]


class TestAffinity:
    def test_recent_plays_make_a_song_loved_and_old_ones_fade(self):
        assert taste.affinity(5 * taste.decay(3), plays=5) >= taste.LOVED
        assert taste.affinity(5 * taste.decay(700), plays=5) < 0.1

    def test_a_rating_speaks_louder_than_plays(self):
        assert taste.affinity(0, rating=8) >= taste.LOVED                  # 4★, never played
        assert taste.affinity(10, plays=10, rating=2) == -1.0              # 1★
        assert taste.affinity(10, plays=10, rating=4) <= -0.6              # 2★

    def test_skips_count_against_an_unrated_song(self):
        assert taste.affinity(2, plays=2, skips=8) < taste.affinity(2, plays=2) - 0.5
        assert taste.affinity(2, plays=2, skips=8, rating=10) >= taste.LOVED   # 5★ stays loved


class TestProfile:
    def test_plays_count_from_the_history_even_after_plex_re_added_the_song(self):
        songs = [song(2, 'Yemyyibq Wafev', 'HUMBLE.')]
        p = taste.build('u', songs, plays(1, 'Yemyyibq Wafev', 'HUMBLE.', 1, 2, 3, 4, 5), now=NOW)
        assert p.songs['2'] >= taste.LOVED and '2' in p.heard

    def test_plays_older_than_the_history_still_count_a_little(self):
        p = taste.build('u', [song(1, 'A', 'x', plays=40, days_ago=500)], now=NOW)
        assert 0 < p.songs['1'] < taste.LOVED

    def test_a_few_disliked_songs_do_not_undo_a_favourite_artist(self):
        songs = [song(i, 'Yemyyibq Wafev', f"s{i}", rating=10) for i in range(10)]
        songs += [song(100 + i, 'Yemyyibq Wafev', f"bad{i}", rating=2) for i in range(3)]
        p = taste.build('u', songs, now=NOW)
        assert p.artists['yemyyibqwafev'] > 0.8

    def test_an_artist_rated_one_star_with_nothing_liked_is_disliked(self):
        p = taste.build('u', [song(1, 'Xiru ZpSie', 'x', rating=2), song(2, 'Xiru ZpSie', 'y', plays=1, days_ago=5)],
                        now=NOW)
        assert 'xiruzpsie' in p.disliked and p.artists['xiruzpsie'] < 0

    def test_seeds_are_loved_songs_loved_lately_first_two_per_artist(self):
        songs = [song(1, 'Old Liwu', 'a', rating=10), song(2, 'Now', 'b'), song(3, 'Now', 'c'), song(4, 'Now', 'd')]
        events = plays(2, 'Now', 'b', 1, 2, 3, 4) + plays(3, 'Now', 'c', 1, 2, 3) + plays(4, 'Now', 'd', 1, 2, 3)
        p = taste.build('u', songs, events, now=NOW)
        assert [s.key for s in p.seeds][:2] == ['2', '3'] or [s.key for s in p.seeds][:2] == ['2', '4']
        assert sum(1 for s in p.seeds if s.artist == 'Now') == 2
        assert '1' in [s.key for s in p.seeds]

    def test_favourites_played_lately_come_first(self):
        songs = [song(i, 'Rated Long Ago', f"r{i}", rating=10) for i in range(6)]
        songs += [song(10 + i, 'Played Now', f"p{i}") for i in range(6)]
        events = [e for i in range(6) for e in plays(10 + i, 'Played Now', f"p{i}", 1, 2, 3, 4)]
        p = taste.build('u', songs, events, now=NOW)
        assert p.favourites(2) == ['playednow', 'ratedlongago']

    def test_plex_similar_artists_of_favourites_are_the_next_to_discover(self):
        songs = [song(i, 'Yemyyibq Wafev', f"k{i}", rating=10, ref='k') for i in range(5)]
        songs += [song(10 + i, 'Wavo Reinqa', f"l{i}", rating=10, ref='l') for i in range(5)]
        songs += [song(20, 'Hjaju', 'heard and not liked', plays=1, days_ago=200)]
        info = {'k': {'similar': ['J. Jima', 'Wavo Reinqa', 'Hjaju', 'Ilo Marsh'], 'styles': ['West Coast Rap'],
                      'moods': ['Confident']},
                'l': {'similar': ['J. Jima', 'Common'], 'styles': ['Conscious Rap'], 'moods': ['Literate']}}
        p = taste.build('u', songs, now=NOW, artist_info=info.get)
        assert list(sorted(p.similar, key=lambda a: -p.similar[a]))[0] == 'jjima'   # two favourites point to it
        assert 'wavoreinqa' not in p.similar                     # already a favourite
        assert 'hjaju' not in p.similar                          # heard, never came to like
        assert set(p.styles) == {'West Coast Rap', 'Conscious Rap'} and 'Confident' in p.moods
        assert p.similar_via['jjima'] == ['Yemyyibq Wafev', 'Wavo Reinqa']


def _profile(**extra):
    songs = [song(i, 'Yemyyibq Wafev', f"k{i}", rating=10, ref='k') for i in range(12)]
    songs += [song(50, 'Xiru ZpSie', 'greedy', rating=2), song(60, 'Urmepkwari', 'Mash', added_days_ago=10)]
    info = {'k': {'similar': ['Ilo Marsh', 'Urmepkwari', 'Ko-Lune'], 'styles': [], 'moods': []}}
    p = taste.build('u', songs, now=NOW, artist_info=info.get)
    for k, v in extra.items():
        setattr(p, k, v)
    return p


class TestFit:
    def test_disliked_artists_and_songs_already_here_score_nothing(self):
        p = _profile()
        assert taste.fit(p, {'artist': 'Xiru ZpSie', 'title': 'new', 'evidence': 1}) == 0
        assert taste.fit(p, {'artist': 'Yemyyibq Wafev', 'title': 'k3', 'evidence': 1}) == 0

    def test_a_chart_song_needs_an_artist_the_user_likes(self):
        p = _profile()
        charts = taste.chart_candidates([{'artist': 'Some Star', 'title': 'hit'},
                                         {'artist': 'Yemyyibq Wafev', 'title': 'new single'},
                                         {'artist': 'Ilo Marsh', 'title': 'Cehduqm Qaf'}], taste.TRENDING)
        assert sorted(c['title'] for c in taste.rank(p, charts, 10)) == ['Cehduqm Qaf', 'new single']

    def test_an_artist_whose_songs_here_are_unheard_scores_less(self):
        p = _profile()
        fresh = taste.fit(p, {'artist': 'Ko-Lune', 'title': 'x', 'evidence': 0.6})
        unheard = taste.fit(p, {'artist': 'Urmepkwari', 'title': 'Sunshine', 'evidence': 0.6})
        assert unheard < fresh * 0.8

    def test_rank_keeps_a_few_per_artist_counting_this_cycles_downloads(self):
        p = _profile()
        cands = [{'artist': 'Ilo Marsh', 'title': f"t{i}", 'evidence': 0.9 - i / 100, 'source': taste.SIMILAR_ARTIST}
                 for i in range(5)]
        assert len(taste.rank(p, cands, 10)) == taste.PICKS_PER_ARTIST
        assert taste.rank(p, cands, 10, taken=Counter({'ilomarsh': taste.PICKS_PER_ARTIST})) == []

    def test_no_source_takes_every_place(self):
        p = _profile()
        p.similar.update({f"x{i}": 1.0 for i in range(6)})
        graph = [{'artist': f"X{i}", 'title': 't', 'evidence': 1.0, 'source': taste.SIMILAR_ARTIST} for i in range(6)]
        songs = [{'artist': 'Ko-Lune', 'title': 'a', 'evidence': 0.6, 'source': taste.SIMILAR_SONG}]
        picked = taste.rank(p, graph + songs, 7, per_source=3)
        assert [c['source'] for c in picked][:4] == [taste.SIMILAR_ARTIST] * 3 + [taste.SIMILAR_SONG]
        assert len(picked) == 7                                   # the rest wait behind, as spares

    def test_a_source_whose_picks_went_badly_weighs_less(self):
        cand = {'artist': 'Ilo Marsh', 'title': 'x', 'evidence': 0.3, 'source': taste.SIMILAR_SONG}
        good = taste.rank(_profile(weights={taste.SIMILAR_SONG: 1.4}), [cand], 5)
        bad = taste.rank(_profile(weights={taste.SIMILAR_SONG: 0.55}), [cand], 5)
        assert good and good[0]['confidence'] > 0.7 and bad == []


class TestCandidates:
    def test_a_song_more_loved_seeds_lead_to_has_stronger_evidence(self):
        p = _profile()
        def lookup(artist, title):
            found = [{'artist': 'Ilo Marsh', 'title': 'Cehduqm Qaf', 'confidence': 0.9, 'source': 'lastfm_similar'}]
            if title == 'k0':
                found.append({'artist': 'Ko-Lune', 'title': 'Harbor Lights', 'confidence': 0.9,
                              'source': 'lastfm_similar'})
            return found
        cands = {c['title']: c for c in taste.similar_song_candidates(p, lookup)}
        assert cands['Cehduqm Qaf']['evidence'] > cands['Harbor Lights']['evidence']
        assert cands['Cehduqm Qaf']['source'] == taste.SIMILAR_SONG
        assert cands['Cehduqm Qaf']['reason'].startswith('Like Yemyyibq Wafev - ')

    def test_similar_artists_bring_their_top_songs_spread_over_the_favourites(self):
        p = _profile()
        p.similar = {'a1': 1.0, 'a2': 0.9, 'a3': 0.8, 'b1': 0.5}
        p.similar_via = {'a1': ['Liwu A'], 'a2': ['Liwu A'], 'a3': ['Liwu A'], 'b1': ['Liwu B']}
        p.names.update({'a1': 'A1', 'a2': 'A2', 'a3': 'A3', 'b1': 'B1'})
        top = lambda name, n: [{'artist': name, 'title': f"{name} hit {i}"} for i in range(n)]
        found = taste.artist_candidates(p, top, artists=3, per_artist=2, per_favourite=2)
        assert sorted({c['artist'] for c in found}) == ['A1', 'A2', 'B1']
        assert all(c['source'] == taste.SIMILAR_ARTIST and 'Liwu' in c['reason'] for c in found)

    def test_top_songs_of_another_act_with_a_similar_name_are_left_out(self):
        p = _profile()
        p.similar, p.names['x'] = {'x': 1.0}, 'X'
        assert taste.artist_candidates(p, lambda name, n: [{'artist': 'X Tribute Band', 'title': 't'}]) == []


def _db(tmp_path, downloads=(), deletions=()):
    path = str(tmp_path / 'music_ai.db')
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE temp_downloads (artist TEXT, track_title TEXT, reason TEXT, confidence REAL, '
                 'created_at TIMESTAMP)')
    conn.execute('CREATE TABLE deletions (title TEXT, artist TEXT)')
    conn.executemany('INSERT INTO temp_downloads VALUES (?, ?, ?, ?, ?)', downloads)
    conn.executemany('INSERT INTO deletions VALUES (?, ?)', deletions)
    conn.commit()
    conn.close()
    return path


class TestPicks:
    def test_downloads_from_before_picks_were_written_down_do_not_count(self, tmp_path):
        path = _db(tmp_path, [('Logne', 'pop it.mp3', 'From popular playlist: RapCaviar', 0.9, '2026-10-30 18:36:22')])
        p = taste.build('u', [song(1, 'Logne', 'pop it', rating=2)], now=NOW)
        assert taste.source_weights(path, p, now=NOW)[taste.POPULAR_PLAYLIST] == 1.0

    def test_each_source_is_weighed_by_how_its_picks_were_taken(self, tmp_path):
        path = _db(tmp_path, deletions=[('Gone Song', 'Deleted Artist')])
        long_ago = NOW - 30 * DAY
        for artist, title, source in (('Loved', 'one', taste.SIMILAR_ARTIST), ('Loved', 'two', taste.SIMILAR_ARTIST),
                                      ('Never', 'played', taste.TRENDING),
                                      ('Deleted Artist', 'Gone Song', taste.TRENDING)):
            taste.record_pick(path, artist, title, source, 0.8, 'r', when=long_ago)
        taste.record_pick(path, 'Too', 'new', taste.SIMILAR_SONG, 0.8, 'r', when=NOW - DAY)
        songs = [song(1, 'Loved', 'one', rating=10), song(2, 'Loved', 'two', rating=9), song(3, 'Never', 'played')]
        weights = taste.source_weights(path, taste.build('u', songs, now=NOW), now=NOW)
        assert weights[taste.SIMILAR_ARTIST] > 1.2 and weights[taste.TRENDING] < 0.8
        assert weights[taste.SIMILAR_SONG] == 1.0                             # nothing old enough to judge


class TestPickedForYou:
    def test_unheard_songs_that_sound_like_loved_ones_best_first(self):
        songs = [song(1, 'Liwu', 'loved', rating=10), song(2, 'Liwu', 'loved too', rating=9),
                 song(10, 'New', 'close'), song(11, 'New', 'far'), song(12, 'Heard', 'already', plays=1, days_ago=9),
                 song(13, 'Xiru ZpSie', 'disliked', rating=0), song(14, 'Xiru ZpSie', 'low', rating=2)]
        p = taste.build('u', songs, now=NOW)
        near = {'1': [('10', 0.05), ('11', 0.25), ('12', 0.01), ('13', 0.02)], '2': [('10', 0.1)]}
        assert taste.picked_for_you(p, lambda key: near.get(key, [])) == ['10', '11']

    def test_a_few_songs_per_artist_even_by_an_artist_never_played(self):
        songs = [song(1, 'Liwu', 'loved', rating=10)] + [song(10 + i, 'Prolific', f"s{i}") for i in range(6)]
        p = taste.build('u', songs, now=NOW)
        assert 'prolific' in p.disliked                     # no more downloads of theirs
        picked = taste.picked_for_you(p, lambda key: [(str(10 + i), 0.01 * i) for i in range(6)])
        assert picked == ['10', '11', '12']                 # but the songs here get heard


class TestPredictions:
    @staticmethod
    def _model(songs, near=None, albums=()):
        for one in songs:
            one.album_ref = dict(albums).get(one.key, '')
        return taste.Predictions(taste.build('u', songs, now=NOW), lambda key: (near or {}).get(key, []))

    def test_an_artist_whose_songs_they_like_promises_more_than_one_they_play_and_skip(self):
        songs = [song(i, 'Liwu', f'loved {i}', rating=10) for i in range(3)]
        songs += [song(20 + i, 'Jiyo', f'loved {i}', rating=10) for i in range(4)]
        songs += [song(30 + i, 'Jiyo', f'hated {i}', rating=2) for i in range(4)]
        songs += [song(50, 'Liwu', 'unheard'), song(51, 'Jiyo', 'unheard'), song(52, 'New', 'unheard')]
        out = self._model(songs).all()
        assert set(out) == {'50', '51', '52'}                              # only what they never heard
        assert out['50'] > out['52'] > out['51']                           # a new artist stands between

    def test_the_album_counts_besides_the_artist(self):
        songs = [song(1, 'Liwu', 'a', rating=10), song(2, 'Liwu', 'b', rating=2),
                 song(10, 'Liwu', 'on the good album'), song(11, 'Liwu', 'on the bad album')]
        out = self._model(songs, albums=(('1', 'x'), ('10', 'x'), ('2', 'y'), ('11', 'y'))).all()
        assert out['10'] > out['11']

    def test_sounding_like_loved_songs_counts_for_and_like_disliked_ones_against(self):
        songs = [song(1, 'Liwu', 'loved', rating=10), song(2, 'Jiyo', 'hated', rating=2),
                 song(10, 'New', 'x'), song(11, 'New', 'y'), song(12, 'New', 'z')]
        model = self._model(songs, {'10': [('1', 0.05), ('11', 0.01)], '11': [('2', 0.05)]})
        assert model.of('10') > model.of('12') > model.of('11')
        assert all(-1 <= model.of(k) <= 1 for k in ('10', '11', '12'))

    def test_nothing_heard_yet_predicts_nothing(self):
        model = self._model([song(1, 'Liwu', 'x')])
        assert model.all() == {'1': 0.0} and model.of('1') == 0.0


class _Playlist:
    playlistType, smart = 'audio', False

    def __init__(self, title, items):
        self.title, self._items, self.deleted, self.summary = title, list(items), False, None

    def items(self):
        return list(self._items)

    def removeItems(self, items):
        self._items = [i for i in self._items if i not in items]

    def addItems(self, items):
        self._items += list(items)

    def reload(self):
        pass

    def delete(self):
        self.deleted = True

    def editSummary(self, text):
        self.summary = text


def _track(key, artist, title, **kw):
    return SimpleNamespace(ratingKey=key, title=title, grandparentTitle=artist, originalTitle=None,
                           grandparentRatingKey=f"a-{artist}", viewCount=kw.get('plays', 0), skipCount=0,
                           userRating=kw.get('rating', 0), lastViewedAt=None, addedAt=None)


class _Server:
    def __init__(self, tracks, playlists=()):
        self.tracks, self.lists, self.created = tracks, list(playlists), []
        self.library = SimpleNamespace(section=lambda name: SimpleNamespace(key=1, searchTracks=lambda: self.tracks))

    def playlists(self):
        return [p for p in self.lists if not p.deleted]

    def createPlaylist(self, title, items):
        made = _Playlist(title, items)
        self.lists.append(made)
        self.created.append(made)
        return made


class TestRefreshForYou:
    @pytest.fixture
    def plex(self, monkeypatch):
        monkeypatch.setattr(taste, 'MIN_LOVED', 1)
        monkeypatch.setattr(taste, 'play_events', lambda *a, **k: [])
        monkeypatch.setattr(taste, 'account_ids', lambda *a, **k: set())
        monkeypatch.setattr(taste, 'song_neighbours', lambda server: lambda key: [('10', 0.05), ('11', 0.1)])
        tracks = [_track(1, 'Liwu', 'loved', rating=10), _track(10, 'New', 'a'), _track(11, 'New', 'b')]
        return tracks

    def test_made_on_the_users_own_account(self, plex):
        admin, user = _Server(plex), _Server(plex)
        assert taste.refresh_for_you(admin, user, 'Music', 'u', is_admin=False) == 2
        assert [t.ratingKey for t in user.created[0].items()] == [10, 11] and not admin.created
        assert user.created[0].summary

    def test_topped_up_in_place_so_a_pin_keeps_working(self, plex):
        old = _Playlist(taste.for_you_playlist_name(), [plex[2]])
        user = _Server(plex, [old])
        taste.refresh_for_you(_Server(plex), user, 'Music', 'u', is_admin=False)
        assert not user.created and not old.deleted and [t.ratingKey for t in old.items()] == [11, 10]

    def test_a_song_stays_until_it_is_listened_to(self, plex, monkeypatch):
        monkeypatch.setattr(taste, 'FOR_YOU_SIZE', 3)
        waiting = _track(20, 'Other', 'not near anything they love')
        played, skipped = _track(21, 'Other', 'played', plays=1), _track(22, 'Other', 'skipped')
        skipped.skipCount = 1
        playlist = _Playlist(taste.for_you_playlist_name(), [waiting, played, skipped])
        user = _Server(plex + [waiting, played, skipped], [playlist])
        assert taste.refresh_for_you(_Server(plex), user, 'Music', 'u', is_admin=False) == 3
        assert [t.ratingKey for t in playlist.items()] == [20, 10, 11]
        monkeypatch.setattr(taste, 'FOR_YOU_SIZE', 2)               # full: nothing new until one is heard
        assert taste.refresh_for_you(_Server(plex), user, 'Music', 'u', is_admin=False) == 3
        assert [t.ratingKey for t in playlist.items()] == [20, 10, 11]

    def test_waiting_songs_count_towards_their_artists_places(self, plex):
        p = taste.build('u', [taste.song_from_plex(t) for t in plex + [_track(12, 'New', 'c')]], now=NOW)
        near = lambda key: [('10', 0.05), ('11', 0.1)]
        assert taste.picked_for_you(p, near, 5) == ['10', '11']
        assert taste.picked_for_you(p, near, 5, kept=['10']) == ['11']
        assert taste.picked_for_you(p, near, 0) == []
        many = {str(k): taste.song_from_plex(_track(k, 'New', f'waiting {k}')) for k in (30, 31, 32)}
        p.by_key.update(many)
        assert taste.picked_for_you(p, near, 5, kept=list(many)) == []

    def test_their_own_description_is_left_alone(self, plex):
        playlist = _Playlist(taste.for_you_playlist_name(), [plex[1]])
        playlist.summary = 'my mix'
        taste.refresh_for_you(_Server(plex), _Server(plex, [playlist]), 'Music', 'u', is_admin=False)
        assert playlist.summary == 'my mix'

    def test_listened_to_is_played_skipped_rated_or_tracked(self, monkeypatch):
        import listening
        monkeypatch.setattr(taste, 'account_ids', lambda *a, **k: {1})
        monkeypatch.setattr(listening, 'heard_by', lambda ids, names=(): {
            '5': listening.Heard(partial=1, artist='A', title='left early'),
            '99': listening.Heard(partial=1, artist='A', title='Re-added')})
        listened = taste.listened_test(None, 'u', False)
        assert listened(_track(1, 'A', 'x', plays=1)) and listened(_track(2, 'A', 'y', rating=4))
        assert listened(_track(5, 'A', 'left early')) and listened(_track(6, 'A', 're-added'))
        assert not listened(_track(7, 'A', 'never'))

    def test_a_user_whose_taste_is_unknown_has_none(self, plex, monkeypatch):
        monkeypatch.setattr(taste, 'MIN_LOVED', 5)
        old = _Playlist(taste.for_you_playlist_name(), [plex[0]])
        user = _Server(plex, [old])
        assert taste.refresh_for_you(_Server(plex), user, 'Music', 'u', is_admin=False) == 0
        assert old.deleted and not user.created


class TestAccounts:
    def test_the_admin_is_the_owner_account_and_users_match_by_name(self):
        admin = SimpleNamespace(
            systemAccounts=lambda: [SimpleNamespace(id=1, name='owner'), SimpleNamespace(id=7, name='Kid'),
                                    SimpleNamespace(id=9, name='Someone Else')],
            myPlexAccount=lambda: SimpleNamespace(users=lambda: [SimpleNamespace(id=8, username='kid', title='Kid')]))
        assert taste.account_ids(admin, 'owner', is_admin=True) == {1}
        assert taste.account_ids(admin, 'kid', is_admin=False) == {7, 8}

    def test_plays_of_other_accounts_are_not_this_users(self):
        rows = [SimpleNamespace(accountID=7, type='track', ratingKey=5, viewedAt=None, grandparentTitle='A', title='x'),
                SimpleNamespace(accountID=9, type='track', ratingKey=6, viewedAt=None, grandparentTitle='B', title='y')]
        admin = SimpleNamespace(history=lambda **kw: rows)
        events = taste.play_events(admin, SimpleNamespace(key=1), {7}, now=NOW)
        assert [e[0] for e in events] == ['5']


class TestLiking:
    """taste.liking: everything known about how the user takes one song."""

    def heard(self, finished=0, partial=0, skipped=0, share=1.0):
        import listening
        h = listening.Heard(finished=finished, partial=partial, skipped=skipped)
        h.fractions = [share] * (finished + partial + skipped)
        return h

    def test_a_rating_still_speaks_loudest(self):
        s = song(1, 'A', 'T', plays=9, rating=2)
        kept = taste.Signals(kept=True, repeats=3, requested=True)
        assert taste.liking(9, s, kept) == -1.0
        assert taste.liking(0, song(1, 'A', 'T', rating=8)) >= taste.LOVED

    def test_tracked_early_skips_count_when_plex_saw_fewer(self):
        s = song(1, 'A', 'T', plays=1, skips=0)
        assert taste.liking(1, s, taste.Signals(heard=self.heard(finished=1, skipped=3))) < 0
        assert taste.liking(1, s) > 0

    def test_a_song_usually_left_halfway_is_liked_less(self):
        s = song(1, 'A', 'T', plays=3)
        through = taste.liking(3, s, taste.Signals(heard=self.heard(finished=3, share=1.0)))
        halfway = taste.liking(3, s, taste.Signals(heard=self.heard(partial=3, share=0.5)))
        assert halfway < through

    def test_partial_listens_count_as_some_listening(self):
        s = song(1, 'A', 'T')
        assert taste.liking(0, s, taste.Signals(heard=self.heard(partial=2, share=0.6))) > 0

    def test_a_song_on_repeat_is_liked_more(self):
        s = song(1, 'A', 'T', plays=2)
        assert taste.liking(2, s, taste.Signals(repeats=2)) == pytest.approx(taste.liking(2, s) + 0.2)

    def test_album_and_artist_ratings_lean_an_unrated_song(self):
        s = song(1, 'A', 'T', plays=1)
        loved_album = taste.Song(**{**s.__dict__, 'album_rating': 10})
        hated_album = taste.Song(**{**s.__dict__, 'album_rating': 2})
        assert taste.liking(1, hated_album) < taste.liking(1, s) < taste.liking(1, loved_album)
        assert taste.liking(1, s, taste.Signals(artist_rating=2)) < taste.liking(1, s)

    def test_kept_in_their_own_playlist_is_loved(self):
        assert taste.liking(0, song(1, 'A', 'T'), taste.Signals(kept=True)) >= taste.LOVED

    def test_asked_for_holds_until_they_skip_it_more_than_they_play_it(self):
        assert taste.liking(0, song(1, 'A', 'T'), taste.Signals(requested=True)) == taste.REQUESTED_LIKING
        skipped = song(1, 'A', 'T', plays=1, skips=4)
        assert taste.liking(1, skipped, taste.Signals(requested=True)) < 0

    def test_plays_again_within_a_day_are_repeats(self):
        events = plays(1, 'A', 'T', 10, 10.5, 30) + plays(2, 'B', 'U', 5)
        assert taste.repeats(events) == {'1': 1}


class TestProfileSignals:
    def test_listens_playlists_requests_and_artist_ratings_reach_the_profile(self):
        import listening
        songs = [song(1, 'A', 'Kept'), song(2, 'A', 'Asked'), song(3, 'B', 'Halfway'), song(4, 'C', 'Unheard', ref='c'),
                 song(5, 'C', 'Rated artist', plays=1, days_ago=1, ref='c')]
        h = listening.Heard(partial=2, artist='B', title='Halfway')
        h.fractions = [0.5, 0.5]
        p = taste.build('ann', songs, now=NOW, listens={'old-key': h}, kept={'1'},
                        requested=[('A', 'Asked')], artist_ratings={'c': 2})
        assert p.songs['1'] >= taste.LOVED and '1' in p.heard
        assert p.songs['2'] == taste.REQUESTED_LIKING and '2' in p.heard     # they sought it out
        assert p.songs['3'] > 0 and '3' in p.heard            # matched by artist and title (Plex re-added it)
        assert '4' not in p.heard and p.songs['4'] < 0        # its artist is rated 1★
        assert p.songs['5'] < taste.liking(1 * taste.decay(1), songs[4])

    def test_only_the_users_own_playlists_count(self):
        class PL(SimpleNamespace):
            def items(self):
                return self.songs
        server = SimpleNamespace(playlists=lambda: [
            PL(title='Road trip', playlistType='audio', smart=False, songs=[SimpleNamespace(ratingKey=1)]),
            PL(title='Soon to go', playlistType='audio', smart=False, songs=[SimpleNamespace(ratingKey=2)]),
            PL(title='You Might Like', playlistType='audio', smart=False, songs=[SimpleNamespace(ratingKey=3)]),
            PL(title='AI: calm piano', playlistType='audio', smart=False, songs=[SimpleNamespace(ratingKey=4)]),
            PL(title='Smart one', playlistType='audio', smart=True, songs=[SimpleNamespace(ratingKey=5)]),
            PL(title='Videos', playlistType='video', smart=False, songs=[SimpleNamespace(ratingKey=6)])])
        assert taste.own_playlist_songs(server) == {'1'}

    def test_requests_are_read_for_that_user(self, tmp_path):
        import json
        (tmp_path / 'discord_requests.json').write_text(json.dumps({
            'Ann': [{'artist': 'A', 'title': 'Asked'}, {'artist': 'A', 'title': ''}], 'bob': [{'artist': 'B', 'title': 'X'}]}))
        assert taste.requested_songs('ann', str(tmp_path)) == [('A', 'Asked', '')]


class TestLasting:
    """Whether a song deserves its place counts every play in full."""

    def test_a_song_finished_long_ago_is_no_dislike(self):
        s = song(1, 'A', 'Old favourite', plays=1, days_ago=300)
        p = taste.build('ann', [s], plays(1, 'A', 'Old favourite', 300), now=NOW)
        assert p.songs['1'] < 0.1                       # not something they play lately
        assert p.lasting['1'] >= 0.3                    # but they heard it through

    def test_three_stars_is_liked_a_little(self):
        assert taste.liking(0, song(1, 'A', 'T', rating=6)) >= taste.RATED_FAIR_LIKING
        assert taste.liking(0, song(1, 'A', 'T', rating=4)) < 0       # 2★


class TestRequests:
    """What a user asked for is what they sought out: loved, found by its file."""

    def test_requests_are_read_with_the_names_and_file_they_were_filed_under(self, tmp_path):
        import json
        (tmp_path / 'discord_requests.json').write_text(json.dumps({'ann': [
            {'artist': 'Some Channel', 'title': 'Song (Official Video)',
             'result': 'Downloaded on retry: /music/albums/Real Artist/An Album/Real Song.mp3'},
            {'artist': 'X', 'title': 'Y',
             'result': 'Downloaded: /music/albums/Band/Record (2001)/Band - Record - 03 - Third Track.flac'},
            {'artist': 'Z', 'title': 'Already here', 'result': 'Track already exists in library'}]}))
        assert taste.requested_songs('ann', str(tmp_path)) == [
            ('Real Artist', 'Real Song', '/music/albums/Real Artist/An Album/Real Song.mp3'),
            ('Some Channel', 'Song (Official Video)', ''),
            ('Band', 'Third Track', '/music/albums/Band/Record (2001)/Band - Record - 03 - Third Track.flac'),
            ('X', 'Y', ''), ('Z', 'Already here', '')]

    def test_a_request_is_found_by_its_file_whatever_the_video_was_called(self):
        s = taste.Song(key='1', artist='Real Artist', title='Real Song', album_artist='Real Artist',
                       path='/music/albums/Real Artist/An Album/Real Song.mp3')
        p = taste.build('ann', [s, song(2, 'B', 'Other')], now=NOW,
                        requested=[('Some Channel', 'Song (Official Video)', s.path)])
        assert p.songs['1'] >= taste.LOVED and '1' in p.heard and '1' in p.loved
        assert '2' not in p.heard

    def test_asking_for_a_song_makes_it_loved_until_it_is_skipped_more_than_played(self):
        assert taste.REQUESTED_LIKING >= taste.LOVED
        skipped = song(1, 'A', 'T', plays=1, skips=3)
        assert taste.liking(1, skipped, taste.Signals(requested=True)) < 0
