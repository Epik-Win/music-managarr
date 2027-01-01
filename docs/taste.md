# Taste: what each user loves, and what they get next

`taste.py` reads each listener the way Plex (and Plexamp's mixes and radios)
does: from their listening history, Plex's music metadata and Plex's sonic
analysis. A cycle uses it to choose which new songs to download for a user; the
daily pass uses it to fill that user's **Picked for You** playlist with songs
already in the library that they haven't heard yet.

## The profile

Built for every user, for every song in the library, at the start of each
of their cycles and by the daily pass. It reads:

- their own view of the library: plays, skips and star ratings of every
  song, and their ratings of albums and artists;
- Plex's play history (only the server owner can read it, so it is read
  through the admin's connection and filtered to the user's accounts);
- their **tracked listens** (`listening.py`, below): how much of each song
  they heard each time, and which they left in the first seconds;
- the songs in **playlists they made themselves** (not MusicAI's own
  playlists, AI playlists or smart playlists), and the songs they **asked
  for** over Discord (their requests thread; `discord_requests.json` keeps
  every song, a playlist or album request's songs one by one).
- the songs of **AI playlists they deleted** (`ai_playlist_memory.py`).

**How much they like each song** (`liking`, −1 to 1):

| Signal | Effect |
|---|---|
| The song's rating | Speaks loudest: 4★ or more is loved (at least 0.55), 3★ at least 0.3, 2★ −0.6 or less, 1★ −1, whatever else is known. |
| Plays | Plex's history (last `TASTE_HISTORY_DAYS`); for what they like *now*, each play counts less the older it is (half after `TASTE_HALF_LIFE_DAYS`). A tracked play heard only in part counts half. |
| Skips | Count against the song by how often it is skipped rather than played: Plex's skip count, or the tracked plays left in their first 30 seconds when there are more of those. |
| How much of it they hear | A song they usually leave before the end (tracked listens) is liked up to 40 % less than one they hear through. |
| On repeat | Played again within a day: +0.1 each time, up to +0.2. |
| The album's and the artist's ratings | For an unrated song, their own rating of its album: 1★ −0.5, 2★ −0.25, 4★ +0.15, 5★ +0.25; of its artist half that. Plex's critic scores of albums and songs (the same for everyone) are never used. |
| Pinned in Plexamp | A pinned album or artist they haven't rated counts as one they rated 5★ ([pins.md](pins.md)). |
| Their own playlists | A song they keep in one is loved (at least 0.5). |
| Asked for | Loved (at least 0.5): they sought it out. Every song they asked for over Discord counts — songs, and each song of a playlist or album request — found by the file it was downloaded to, else by name. It holds while they haven't skipped the song more often than they played it. |
| From a Spotify playlist they follow | Liked as a 4★ song (`FOLLOWED_LIKING`, 0.55) while they don't skip it more than they play it |
| In an AI playlist they deleted | `DISMISSED_LIKING` (0.3) less, and counted as heard; a song they rated says so itself, and one they kept playing stays liked |

A song scoring `0.5` or more is **loved**, `0.3` or more **liked** (heard
through once, rated 3★, kept or asked for). A song is **heard** once they
played, skipped or rated it or keep it in a playlist; a song nobody has heard
says nothing about anyone's taste. A play Plex recorded for a song it has
since re-added (moved, re-tagged) is matched to the song by artist and title,
and so is a tracked listen.

Two values are kept per song. For picking what comes next, recent plays
count most. For whether a song deserves its place in the library, every play
counts in full (a song finished months ago is no dislike): that one is
stored in each user's `track_scores` (`liking`, `heard`, and `score`, the
liking or 0), which the library review and album completion read ([library.md](library.md)).

### The listening tracker

Plex keeps play counts, skip counts and a history of finished plays, but not
how much of a song someone heard before moving on. `listening.py` (started
with MusicAI, restarted if it stops) looks at Plex's sessions every
`LISTEN_POLL_SECONDS` (5) through the server owner's connection, which sees
every listener, and writes one row per play to `DATA_DIR/listening.db`: the
listener's account, the song, the player and device, when (with the hour and
weekday), how far into the song they got, how long they actually listened
(seeking ahead and pauses don't count) and how it ended: **finished** (to the
last tenth or the last 15 seconds), **skipped** (left in its first 30 seconds
or 30 %) or **partial**. A song played again straight after is a second play;
a play still going when MusicAI stops is not recorded.

**How much they like each artist** comes from that artist's songs: the loved
ones add, the disliked ones take off half as much. An artist with many loved
songs and a few rated low is still a favourite. **Favourites** are ordered
by that and by how much they were played lately.

### Taste groups

A listener rarely likes one kind of music. Every song is put in a **taste
group** by the genres Plex lists for its album, else its artist: "Rap &
hip-hop", "Rock & pop", "Classical & soundtracks" (classical, film, game and
stage music), "Electronic & dance", "R&B & soul", "Jazz, blues & vocal",
"Country & folk", "Latin & world", "Religious", "Holiday". A genre such as
"Rap/Hip Hop/Latin Music" counts by its first part that names a group. A
liked song without genres goes to the group of most of the library songs
that sound like it (Plex's sonic analysis). An artist belongs to the group of
most of their liked songs.

The user's groups are those with at least `TASTE_GROUP_MIN_SONGS` (10) liked
songs making at least `TASTE_GROUP_MIN_SHARE` (3 %) of what they like; each
has a **share**, the liking of its songs (recent plays counting most). Each
group gets:

- its own **seeds**, as many as its share of `TASTE_SEEDS` (two at least);
- its own **similar artists**, from its ten favourites, weighed within the
  group, so the artists like a small group's favourites count there as much
  as the biggest group's do in theirs;
- its share of every list of **picks**: one place each first, the rest in
  proportion to the shares, the groups taking turns. A group with too few
  candidates leaves its places to the others.

A user whose songs fall in no group is read as one taste: one set of seeds
and one ranking.

**Seeds** are the loved songs, the ones loved lately first, at most two per
artist (`TASTE_SEEDS`); liked songs fill the places the loved ones leave.
A taste is **known** once `TASTE_MIN_LOVED` (10) songs are liked or loved, so
a listener who rarely plays a song twice is read from what they hear
through.

From Plex's metadata of the favourite artists (the 40 most liked) come their
**styles** and **moods** and Plex's **similar artists**. An artist that
several favourites list is the next one to discover. Artists already loved,
disliked, or heard without being liked are not.

**Disliked artists** get no more downloads: one of their songs rated 1★ and
none 3★ or more, or five of their songs here for a month and none played.

The profile in short (favourites, styles, moods, artists to discover, seeds,
the weight of each source) is written to `taste.json` in the user's data
folder, and the cycle logs it.

## What a cycle downloads

Every candidate is scored against the profile, 0–1:

- **evidence**: how strongly its source ties it to this user. A song like
  loved seeds scores higher the more seeds lead to it and the more they are
  loved. Songs like a seed come from YouTube Music's radio of the song,
  Deezer's radio of its artist (counting for less) and Last.fm's similar songs
  (while Last.fm answers: since December 2026 it refuses keys without
  Last.fm Pro, and MusicAI stops asking it for the rest of the cycle once it
  does). A song belongs to the taste group of the seeds that led to it most. A top song of an artist Plex lists
  with the favourites scores by how strongly they are listed (and its rank
  among that artist's songs). A chart or playlist hit gets a small base
  score: it is popular, but nothing ties it to this user.
- **the artist**: how the user feels about it, how close Plex or Deezer puts
  it to their favourites of that group, or how many of the group's seeds'
  radios play it.

`score = 0.55 × evidence + 0.45 × artist`, times the **source's weight**
(below). Disliked artists and songs already in the library score 0. An
artist with songs here the user has never heard scores less: those songs come
first, in Picked for You. A candidate below `TASTE_MIN_FIT` is dropped. The
best of each taste group go first, the groups taking turns by their share
(above), at most `TASTE_PICKS_PER_ARTIST` per artist across the whole cycle.
Without taste groups, past 60 % of "You Might Like" a source's songs wait
behind the other sources' (as spares for songs that fail to download), so
every source has picks to be judged by.

| Stage | Without a known taste | With one (`TASTE_MIN_LOVED` songs liked) |
|---|---|---|
| Trending charts | `CHART_PICKS` taken in turn from every chart (each song once, two per artist), the artists they already like first | The `CHART_PICKS` that fit best, shared by the taste groups (a song's group is its artist's, else the one the chart is named after); none if none fit |
| Popular playlists | `CHART_PICKS` taken in turn from every playlist, the same way | The same as the charts |
| Songs for "You Might Like" | Last.fm songs similar to the last songs played | `TASTE_PICKS` songs: like the seeds, and top songs of similar artists, shared by the taste groups |
| Album completion | The missing songs of albums they love | The same |

## Learning from what was picked

Every song a cycle picks on its own is written down with its source (`picks`
table in the user's database). Once the user has had `14` days to hear one,
it counts for its source:

| The user | Counts |
|---|---|
| loves it | 1 |
| played it | 0.6 |
| never played it | 0.15 |
| skips it or rated it low; it was deleted | 0 |

A source's weight is `0.5 + (sum + 1) / (count + 2)`: 1.0 with nothing to
judge, up to 1.5 for a source whose picks are loved, down to 0.5 for one
whose picks go unheard or get deleted. The sources are similar songs, song and
artist radios, similar artists, trending, popular playlists and
album completion.

## Picked for You

Once a day (`fix_metadata_daemon.py`), every user whose taste is known gets a
**Picked for You** playlist on their own account: up to `FOR_YOU_SIZE` library
songs they have never played, rated or skipped, that sound most like their
loved songs. It uses Plex's sonic analysis: each seed's sonic neighbours
(`/library/metadata/<id>/nearest`, up to `SONIC_MAX_DISTANCE`) count by how
loved the seed is and how close they sound. At most three songs per artist;
none by an artist the user rated low or keeps skipping. Artists disliked only
because their songs were never played are in: this is where those songs get
heard.

A song stays in the playlist until the user has listened to it: played,
skipped or rated it, or left it early (a tracked listen, `listened_test`).
Each day the songs listened to leave and new picks take their places, so a
full playlist nobody has touched stays as it is. The songs still waiting count
towards the three per artist. The playlist is changed in place (a pin keeps
working) and deleted once nothing is left in it. A user whose taste isn't
known yet gets no new picks.

New songs get Plex's sonic analysis during Plex's nightly maintenance, so a
song downloaded today can be picked from tomorrow on.

Sonic analysis needs Plex Pass and the library's "sonic analysis" setting.
Without it, Picked for You stays empty and the downloads work as above.

## Predicting songs you haven't heard

An AI playlist ([discord.md](discord.md#ai-playlists)) is mostly songs the
listener has never heard, so each of those needs a judgment too
(`taste.Predictions`). It is the average of three, all learnt from the songs
they have heard, by the one judgment every other part uses:

- how much they came to like the other songs of the **artist**;
- how much they came to like the other songs of the **album**;
- how much they like the songs that **sound** most like it (Plex's sonic
  analysis, the closest counting most).

They are averages, not sums: an artist played a lot, half of it skipped,
promises less than one with a few songs, all loved. Each starts from the
listener's own overall average, so one song alone says little, and an artist
they have never heard stands between the ones they love and the ones they
skip. Nothing is stored: a playlist is made from the taste of that moment.

## Explore Different Taste

Every other pick follows what a listener already loves, so a kind of music
they never gave a chance would stay away for good. **Explore Different Taste**
(`explore.py`) gives it one: now and then, one song of a kind of music they
have hardly tried, in a small playlist on their own account. It has no number
to fill. A song only comes when there is good reason to think they will love
it, and most nights may well bring none.

**Which kinds.** Thirteen kinds, finer than the taste groups: jazz (with vocal
classics), blues, country, folk, Latin, reggae, world music, soul and R&B,
soundtracks, classical, electronic, rap, pop and rock. For each, MusicAI counts
the songs the listener tried and the ones they took to:

| The listener | The kind |
|---|---|
| likes 20 of its songs, or enough for a taste group | is theirs already; the other playlists serve it |
| tried 5 of its songs or more and took to fewer than about 3 in 10 | is left alone |
| anything else | is open |

Religious, holiday, children's and spoken recordings are never offered.

**Which song.** The songs they love, of any kind, are looked up in YouTube
Music's song radio, which is made from what people play together. A song of an
open kind is taken only when all of this holds:

- songs by at least `EXPLORE_VOTES` (3) different artists they love lead to it
  (a duet counts once, and not at all when it is with the song's own artist);
- Deezer lists it as that kind, and as none of the kinds they already like
  (pop and rock aside, which Deezer adds to much blues and country);
- at least half of what its artist is known for is of that kind too;
- they never heard it, never turned it or its artist down, and it is no live
  version or remix.

The song most of their artists lead to goes first, then a kind that isn't in
the playlist yet. The bar comes from real listening: songs that loved songs by
three other artists led to were loved nearly twice as often as the rest, and
with fewer artists the odds were lower. How much a song sounds like loved ones
(sonic analysis) and how well known it is said nothing about whether it would
be loved, so neither counts.

**How it fills.** One song a night at most, from `PINNED_PLAYLIST_HOUR` (3) on.
A song the library has is used as it is; another is downloaded, on probation
like every pick. When it can't be found, the next best is tried, three at most.
Each stays until they have listened to it, and with `EXPLORE_SIZE` (12) songs
waiting nothing is added. The playlist's description says for each song which
of their artists led to it.

**How it learns.** The songs in it are judged like any other. One they love
leads to others of its kind; one they skip, or take out unheard, counts against
its kind. A song taken out never comes back, nor does its artist. Once a kind
is theirs, their cycles and Picked for You take over.

## Are You Sure?

Stars are what a listener says; their listening is what they do
(`are_you_sure.py`). Once a day each listener's rated songs are compared with
their tracked plays since the rating was last given (re-rating a song starts
it over). A song is doubtful when it has at least `ARE_YOU_SURE_MIN_PLAYS` (8)
plays on at least `ARE_YOU_SURE_MIN_DAYS` (3) different days, and at least
`ARE_YOU_SURE_SHARE` (80 %) of them contradict its stars: left in the first
seconds for a 4★ or 5★ song, heard to the end for a 1★ or 2★ song. 3★ says
nothing either way.

A listener with at least `ARE_YOU_SURE_MIN_SONGS` (3) doubtful songs gets an
**Are You Sure?** playlist on their own account, whose description says what
each song was rated and how it was played. A song leaves it once it is no
longer doubtful (re-rated, or played as its stars say), and the playlist goes
once it is empty. It is meant to be rare: on real listening, none of 600
rated songs came close. `ENABLE_ARE_YOU_SURE=false` turns it off; its songs
never count as the listener's own choice.

