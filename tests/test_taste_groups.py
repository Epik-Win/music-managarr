"""Taste groups: a listener's liked songs split by kind of music, each group
with its own seeds, similar artists, share of the picks and top artists."""
from collections import Counter

import pytest

import taste

RAP, ROCK, SCORES = 'Rap & hip-hop', 'Rock & pop', 'Classical & soundtracks'


@pytest.mark.parametrize('genres, group', [
    (('Pop/Rock',), ROCK),
    (('Rap/Hip Hop/Latin Music',), RAP),
    (('Films/Games/Film Scores',), SCORES),
    (('Stage & Screen',), SCORES),
    (('Classical',), SCORES),
    (('Electro/Techno/House/Dance',), 'Electronic & dance'),
    (('K-Pop',), 'Latin & world'),
    (('Rock/Films/Games/Film Scores',), ROCK),        # the first part that names a group decides
    (('Comedy/Spoken', 'Rap'), RAP),                  # the album's says nothing: the artist's does
    (('R&B',), 'R&B & soul'),
    ((), None),
    (('Comedy/Spoken',), None),
])
def test_a_songs_group_comes_from_its_genres(genres, group):
    assert taste.group_of_genres(genres) == group


def _songs(spec):
    """[(artist, genre, count)] → loved songs (5★), one artist per entry."""
    out, n = [], 0
    for artist, genre, count in spec:
        for i in range(count):
            n += 1
            out.append(taste.Song(key=str(n), artist=artist, title=f'{artist} song {i}', rating=10,
                                  genres=(genre,) if genre else ()))
    return out


SPEC = [('Rapper A', 'Rap', 12), ('Rapper B', 'Rap', 12), ('Rapper C', 'Hip Hop', 10), ('Rapper D', 'Rap', 6),
        ('Band A', 'Pop/Rock', 8), ('Band B', 'Pop/Rock', 8), ('Band C', 'Rock', 4),
        ('Composer', 'Films/Games/Film Scores', 6), ('Pianist', 'Classical', 6),
        ('Crooner', 'Vocal', 3)]


@pytest.fixture
def profile(monkeypatch):
    monkeypatch.setattr(taste, 'MIN_LOVED', 1)
    return taste.build('u', _songs(SPEC))


def test_the_groups_a_user_likes_and_their_shares(profile):
    assert list(profile.groups) == [RAP, ROCK, SCORES]
    assert profile.group_songs == {RAP: 40, ROCK: 20, SCORES: 12}
    assert abs(sum(profile.groups.values()) - 1) < 0.01
    assert profile.groups[RAP] > profile.groups[ROCK] > profile.groups[SCORES]
    # Three vocal songs are too few to be a group of their own.
    assert 'Jazz, blues & vocal' not in profile.groups
    assert profile.artist_group[taste.artist_key('Composer')] == SCORES


def test_every_group_has_its_own_seeds(profile):
    groups = Counter(profile.seed_group.values())
    assert set(groups) == {RAP, ROCK, SCORES}
    assert groups[RAP] > groups[ROCK] >= groups[SCORES] >= 2
    assert all(n <= taste.SEEDS_PER_ARTIST for n in Counter(taste.artist_key(s.artist) for s in profile.seeds).values())


def test_the_top_artists_are_the_favourites_of_each_group(profile):
    top = profile.top_artists(3)
    assert len(top[RAP]) == 3 and set(top[ROCK]) == {taste.artist_key(a) for a in ('Band A', 'Band B', 'Band C')}
    assert set(top[SCORES]) == {taste.artist_key('Composer'), taste.artist_key('Pianist')}
    summary = profile.summary()
    assert [g['group'] for g in summary['groups']] == [RAP, ROCK, SCORES]
    assert summary['groups'][2]['top_artists'] and summary['groups'][2]['liked_songs'] == 12


def test_the_places_are_shared_one_each_first_then_by_share(profile):
    quota = profile.quotas(20)
    assert sum(quota.values()) == 20 and all(n >= 1 for n in quota.values())
    assert quota[RAP] > quota[ROCK] > quota[SCORES]
    assert profile.quotas(2) == {RAP: 1, ROCK: 1, SCORES: 0}


def test_a_liked_song_without_genres_goes_where_the_songs_that_sound_like_it_are(monkeypatch):
    monkeypatch.setattr(taste, 'MIN_LOVED', 1)
    songs = _songs(SPEC) + [taste.Song(key='x', artist='Unknown', title='untagged', rating=10)]
    rock_keys = [s.key for s in songs if s.artist.startswith('Band')]
    p = taste.build('u', songs, neighbours=lambda key: [(k, 0.05) for k in rock_keys[:3]] + [('1', 0.29)])
    assert p.song_group['x'] == ROCK and p.artist_group[taste.artist_key('Unknown')] == ROCK


def test_without_genres_everything_works_as_one_taste(monkeypatch):
    monkeypatch.setattr(taste, 'MIN_LOVED', 1)
    p = taste.build('u', [taste.Song(key=str(i), artist=f'A{i}', title='t', rating=10) for i in range(30)])
    assert p.groups == {} and len(p.seeds) == taste.SEEDS and not p.seed_group


def _cand(artist, title, group, evidence=0.9, source=taste.SONG_RADIO):
    return {'artist': artist, 'title': title, 'group': group, 'evidence': evidence, 'source': source}


def test_the_biggest_group_cannot_take_every_place(profile):
    cands = [_cand(f'Rap act {i}', 'x', RAP, 1.0) for i in range(30)]
    cands += [_cand(f'Rock act {i}', 'x', ROCK, 0.7) for i in range(30)]
    cands += [_cand(f'Score act {i}', 'x', SCORES, 0.7) for i in range(30)]
    picked = taste.rank(profile, cands, 20)
    by_group = Counter(c['group'] for c in picked)
    assert by_group == Counter(profile.quotas(20))
    # The groups take turns from the first places on.
    assert {c['group'] for c in picked[:3]} == {RAP, ROCK, SCORES}


def test_a_group_without_candidates_leaves_its_places_to_the_others(profile):
    cands = [_cand(f'Rap act {i}', 'x', RAP) for i in range(30)] + [_cand('Band Z', 'y', ROCK)]
    cands += [_cand('Somebody', 'z', '', 0.95)]
    picked = taste.rank(profile, cands, 10)
    assert len(picked) == 10 and Counter(c['group'] for c in picked)[ROCK] == 1
    assert not any(c['artist'] == 'Somebody' for c in picked[:9])


def test_charts_and_playlists_are_placed_by_artist_or_by_their_name(profile):
    assert profile.group_for({'artist': 'Band A', 'title': 'new'}) == ROCK
    assert profile.group_for({'artist': 'New act', 'reason': 'Billboard Trending Alternative #8'}) == ROCK
    assert profile.group_for({'artist': 'New act', 'reason': 'From popular playlist: RapCaviar'}) == RAP
    assert profile.group_for({'artist': 'New act', 'reason': 'From popular playlist: Beast Mode'}) is None


def test_songs_like_a_seed_belong_to_its_group_and_count_for_the_service_that_found_them(profile):
    rock_seeds = [s for s in profile.seeds if profile.seed_group[s.key] == ROCK]

    def lookup(artist, title):
        if (artist, title) in {(s.artist, s.title) for s in rock_seeds}:
            return [{'artist': 'New Band', 'title': f'echo of {title}', 'source': 'ytmusic_radio'},
                    {'artist': 'Radio Band', 'title': 'Same song', 'source': 'deezer_artist_radio', 'weight': 0.8}]
        return [{'artist': 'MC New', 'title': 'Bars', 'source': 'lastfm_similar', 'confidence': 0.9}]
    cands = {(c['artist'], c['title']): c for c in taste.similar_song_candidates(profile, lookup)}
    radio = cands[('Radio Band', 'Same song')]
    assert radio['group'] == ROCK and radio['source'] == taste.ARTIST_RADIO
    assert radio['artist_support'] > 0                     # several rock seeds' radios play it
    assert cands[('MC New', 'Bars')]['source'] == taste.SIMILAR_SONG
    assert cands[('MC New', 'Bars')]['group'] in (RAP, SCORES)
    first = cands[(f'New Band', f'echo of {rock_seeds[0].title}')]
    assert first['group'] == ROCK and first['source'] == taste.SONG_RADIO and 'weight' not in first


def test_similar_artists_are_gathered_and_weighed_within_each_group(monkeypatch):
    monkeypatch.setattr(taste, 'MIN_LOVED', 1)
    songs = _songs(SPEC)
    for s in songs:
        s.artist_ref, s.album_artist = 'ref-' + s.artist, s.artist
    similar = {'Rapper A': ['MC One', 'MC Two'], 'Band A': ['Rock One'], 'Composer': ['Score One']}
    info = lambda ref: {'similar': similar.get(ref[4:], []), 'styles': [], 'moods': []}
    p = taste.build('u', songs, artist_info=info, related=lambda name: ['Deezer Pal'] if name == 'Pianist' else [])
    assert p.similar[taste.artist_key('Rock One')] == 1.0 and p.similar[taste.artist_key('Score One')] == 1.0
    assert p.similar_group[taste.artist_key('Score One')] == SCORES
    assert p.similar_group[taste.artist_key('Deezer Pal')] == SCORES
    tops = lambda name, n: [{'artist': name, 'title': f'{name} hit {i}'} for i in range(n)]
    cands = taste.artist_candidates(p, tops, artists=6)
    assert {c['group'] for c in cands} == {RAP, ROCK, SCORES}
