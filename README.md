# MusicAI

A self-hosted music curator for Plex. MusicAI watches what each member of a
Plex Home listens to, learns their taste, downloads new music that fits it,
keeps everything in one clean `Artist/Album/Title` library (organized by
Lidarr when you have it), and removes what nobody listens to. Members request
songs, albums and playlists by pasting a YouTube, Spotify, TikTok or Shazam
link in a Discord channel.

It runs as one Docker container next to Plex, with all download traffic
going through a Mullvad VPN tunnel inside the container.

## The goal: music people love

**The goal is not a nice-looking, complete music library. It is a library of
songs its users truly love and want to listen to.** Everything MusicAI does
follows from that:

- **Songs come first.** What people play stays; what they skip or rate low
  goes, and goes first when the disk fills up, even when that leaves an album
  incomplete, and whoever brought the song, Lidarr included.
- **Albums people like are kept whole when possible.** A song counts a little
  more when people like the other songs of its album, and the missing songs of
  an album someone clearly loves are fetched. It is a small weight, never
  enough to keep a song people dislike.
- **A whole discography only for who asks.** A disk full of songs nobody plays
  helps no one, so no cycle downloads an artist's back catalogue. A user who
  wants one pins the artist in Plexamp.
- **A song has to earn its place.** Every song MusicAI picks is on trial until
  someone likes it.
- **What users do decides**, not charts, popularity or tidiness: plays, skips,
  ratings, playlists and requests.

## Features

- **Per-user taste, read the way Plex reads it.** Every Plex Home user's
  liking of every song comes from their own play history (recent plays
  counting most), how much of each song they actually hear (a listening
  tracker follows every play), skips, plays on repeat, their ratings of
  songs, albums and artists, the playlists they made and the songs they
  asked for; and from Plex's own music data: the similar artists, styles and
  moods of their favourites, and Plex's sonic analysis. One judgment is used
  everywhere. See [docs/taste.md](docs/taste.md).
- **New music that fits.** Each cycle fulfils queued requests, completes
  albums the user loves, and downloads songs picked for that user, a share
  for each of their taste groups (rap, rock & pop, soundtracks...): songs like the ones they love, the
  most popular songs of the artists Plex lists with their favourites, and
  only those trending (Billboard by genre, TikTok, Spotify) or popular
  playlist songs that fit them. How the user takes to each kind of pick
  (loved, played, never played, deleted) weighs its next picks. Every user
  gets two playlists of the new songs: "Trending Now for You" (the chart and
  playlist songs) and "You Might Like" (the songs picked from their taste,
  albums they love). **A song stays in its
  playlist until they have listened to it**, however many cycles later.
- **Picked for You.** Every day each user gets library songs they haven't
  heard yet that sound like the ones they love (Plex's sonic analysis), in a
  playlist on their own account. Songs they haven't listened to stay in it;
  new picks take the place of the others.
- **Explore Different Taste.** A song now and then of a kind of music a listener
  has hardly tried, only when several artists they love lead to it: people who
  play those play it too. One a night at most, many nights none. See
  [docs/taste.md](docs/taste.md#explore-different-taste).
- **Pins.** Pin an album in Plexamp and the songs it lacks are downloaded; pin
  an artist and their whole catalogue is, new releases included. Lidarr
  searches first, MusicAI gets what is left. Pin a playlist and it gets one new
  song a night that sounds like it. Nothing pinned is ever deleted by
  the library review. `/pins` shows how far each pin is. See
  [docs/pins.md](docs/pins.md).
- **Followed Spotify playlists.** `/follow_playlist` with a public Spotify
  playlist link: every song in it is downloaded, also the ones added later,
  and counts as a song the listener likes. No Plex playlist is made; the list
  of what they follow stays at the bottom of their private thread, and
  `/unfollow_playlist` stops one. See
  [docs/discord.md](docs/discord.md#followed-playlists).
- **"Are You Sure?"** Rarely, a listener whose stars and listening disagree
  about several songs, again and again (rated 4★ or 5★ but skipped nearly
  every time, or 1★ or 2★ but heard through), gets a playlist of them that
  suggests re-rating them. See [docs/taste.md](docs/taste.md#are-you-sure).
- **AI playlists.** `/ai_playlist` in Discord: describe a playlist in your
  own words and the local AI fills it from the library's own songs: mostly
  ones you have never heard, chosen by what the taste model predicts you will
  like, with a few you love between them. It is on your Plex account, so it
  shows in Plexamp. See
  [docs/discord.md](docs/discord.md#ai-playlists).
- **A library that cleans itself.** Songs MusicAI picks on its own start on
  probation, judged only on what listeners did with them: plays, skips and
  ratings. A song someone loves graduates; one its listeners skipped or rated
  low is deleted after a full cycle, and the fuller the disk, the more a song
  has to be liked to stay; a song nobody has heard yet waits. When the disk
  runs low (checked every night), songs two users rated low go first, then
  those everyone who heard them dislikes, then the least liked; songs on an
  album people like are kept a little longer. See
  [docs/library.md](docs/library.md).
- **Requests over Discord**, each user in their own private thread, with the
  channel itself showing only the pinned download-cycle status and a short
  guide. When the local AI
  is only guessing which search result is the requested song, the requester
  picks it from a list (or "None of them match", which tries the next
  source). See
  [docs/discord.md](docs/discord.md).
- **The year in music.** In December, everyone gets a secret link of their own:
  open it, sign in with Plex, and watch your year of listening as a full-screen
  story, with your songs playing. See
  [docs/discord.md](docs/discord.md#the-year-in-music).
- **Metadata that gets fixed.** Drop a mistagged song in a Plex playlist
  called *Fix Metadata* and it is fingerprinted (or identified by its sung
  lyrics), retagged, refiled and given cover art. A daily scan repairs the
  whole library. What neither can identify goes to the admin's *Manual Fix*
  playlist, and with [Debugarr](https://github.com/Epik-Win/debugarr) to the
  local AI first: once it has been through a batch, the admin gets one
  message about it (what was fixed, what needs them) and can answer with
  the right names. See
  [docs/fix-metadata.md](docs/fix-metadata.md).
- **Lyrics in Plex.** Songs get a synced `.lrc` (or plain `.txt`) lyrics
  file from LRCLIB when it has them, on download and in a daily pass.
- **Lidarr as the librarian** — its folders, naming, upgrades and new
  releases. See [docs/lidarr.md](docs/lidarr.md).
- **The admin's Delete playlist:** songs the admin puts in a Plex playlist
  called *Delete* are deleted on the next daily pass, no matter what, and
  blacklisted (requesting one again brings it back). Lidarr deletes its own
  files and stops wanting their album. See [docs/library.md](docs/library.md).
- **The admin's one star (off by default):** switched on with
  `/one_star_delete`, a song the admin rates exactly one star is deleted
  within a minute, without blacklisting it; songs rated one star while it was
  off are not deleted when it is switched back on.
- **No passwords.** Only the Plex admin's token is configured; each Plex Home
  user's token is derived from it, so each user's history is read as them.

## How it works

`docker/entrypoint.sh` starts the Mullvad daemon and hands off to
`entrypoint.py`, the manager, which runs:

| Process | File | Purpose |
|---|---|---|
| Manager | `entrypoint.py` | Reads the users, finds their Plex tokens, runs the nightly check (`cycle_activity.py`) and restarts companion processes that exit. |
| Cycle worker | `app.py cycle-once` | One short-lived process per user a cycle is worth it for, in turn: a full analysis and download cycle with that user's token and database. |
| Library review | `library_review.py` | After a night's cycles: graduation, end of probation, disk space. |
| Discord bot | `discord_bot.py` | Requests, slash commands, the cycle-status message, admin notices. |
| Listening tracker | `listening.py` | How much of each song every listener hears, from Plex's sessions (`listening.db`). |
| AI playlists | `ai_playlist.py` | `/ai_playlist`: filters read by the AI, then artists and songs chosen by number from the library's lists; the taste model picks among those that fit, mostly songs the listener has never heard. |
| Metadata daemon | `fix_metadata_daemon.py` | Daily: the admin's Delete playlist, Fix Metadata playlists, library repair, Manual Fix, album reconcile, Picked for You, Explore Different Taste, lyrics files; moved songs back in their playlists. |
| One-star watcher | `one_star_watcher.py` | While switched on, deletes songs the admin rates exactly one star. |
| ARL page | `arl_server.py` | Renews the Deezer login; listens only while it has expired. The local AI can renew it first (`arl_auto.py`, off by default). |

**Every night**, at the quietest hour (the start of the three hours in which
all listeners together played least over the last eight weeks), the manager
checks each user's listening and runs a download cycle only for those it is
worth it for (`cycle_activity.py`):

- **busy lately**: more plays in the last `CYCLE_RECENT_DAYS` (3) days than
  they usually play in that many days, and at least one;
- **something new to learn from**: at least `CYCLE_MIN_PLAYS` (40) plays since
  their last cycle (played through, in part or skipped: each says something
  about their taste, which the cycle reads again from all of it);
- **the last batch had its chance**: at least `CYCLE_MIN_DAYS` (7) days since
  their last cycle.

Someone who listens a lot gets new music about once a week, someone who
listens little after the days they do, someone who stopped listening none.
Plays come from the listening tracker and from Plex's history. Those users'
cycles run one after another (admin first). The state is kept on disk
(`DATA_DIR/cycle_schedule.json`): a restart doesn't move the check, and an
interrupted night carries on with the users still due. A user's cycle:

1. **Analyse** — score every track for this user, and read their taste
   ([docs/taste.md](docs/taste.md)).
2. **Skip inactive users** — no play in `USER_ACTIVITY_WINDOW_DAYS` days
   (from Plex's last-played dates, not old counts or ratings) and the cycle
   is skipped (a second guard: the nightly check only starts cycles for
   users who played lately). Plex being unreachable is not a skip: the worker exits so the
   manager retries.
3. **Album completion**, **trending**, **queued Discord requests**,
   **popular Spotify playlists**, and
   **songs picked from their taste** (songs like their loved songs from
   YouTube Music's song radio, Deezer's artist radio and Last.fm, and top
   songs of the artists Plex and Deezer list with their favourites). Once a
   user's taste is known, trending charts and popular playlists keep only the
   songs that fit it, and every taste group gets its share of the picks. They always leave
   out artists the user clearly doesn't like: one of their
   songs rated 1★ or less and none 3★ or more, or five or more of their songs
   in the library for a month and none ever played. Album completion is for
   albums the user clearly loves — `ALBUM_COMPLETION_MIN_LOVED` (3) songs
   scoring `ALBUM_COMPLETION_SCORE` (0.55) or rated 4★ — and downloads only
   the songs missing from Deezer's track list of that release (the one
   holding the songs already here), at most two albums a cycle. A song the
   library review deleted is not fetched again.
4. **Finalise** — songs two users dislike go on the soon-to-go list, the
   user's "Soon to go", "Trending Now for You" and "You Might Like"
   playlists are refreshed, and folders of one album under an artist ("37",
   "37 (Deluxe Edition)") are merged — never albums of different artists that
   share a name. The trending charts' and popular playlists' new songs go in
   "Trending Now for You", the similar tracks' and album
   completion's in "You Might Like" (a user's own requests go in neither).
   Only songs the user has listened to (played, skipped or rated) leave the
   two playlists; the others stay for as many cycles as it takes. A playlist
   with nothing left is deleted, and so are duplicate copies, once the songs
   still waiting in them are in the one kept.

Each user's cycle writes its stage and its result to files of its own
(`cycle_status.py`: `DATA_DIR/cycle_running_<user>.json`,
`cycle_complete_<user>.json`, `cycle_skipped_<user>.json`), which the bot
turns into the status message.

**Users** come from one file, `WIZARR_MAPPING_FILE`: a JSON object of
`{"discord_handle": "plex_username"}` (Wizarr maintains it as people are
invited; you can also write it by hand). The first entry is the admin, whose
token is `PLEX_TOKEN`; `DISCORD_TO_PLEX_MAPPING_ADMIN` overrides that. It is
re-read every cycle and whenever someone joins the Discord server.

## Requirements

- Docker with Compose, on the host or LAN of a Plex server with a music
  library and Plex Home users
- A Mullvad account, and a Deezer account (its `arl` cookie)
- An OpenAI-compatible LLM endpoint (llama.cpp, LM Studio, vLLM, Ollama …)
- Optional: Lidarr, a Discord bot, a Whisper endpoint and SearXNG (lyrics
  identification), API keys for Last.fm, Discogs, AcoustID, ACRCloud, Genius

## Quick start

```bash
git clone <this repository> musicai && cd musicai
cp .env.example .env                                   # secrets and per-site values
cp docker-compose.example.yml docker-compose.yml       # host paths, IPs, services
$EDITOR .env docker-compose.yml
docker compose pull
docker compose up -d
docker logs -f musicaio
```

The `musicai` and `metadata-proxy` services run one published GitHub
Container Registry image,
[`ghcr.io/epik-win/music-managarr`](https://github.com/Epik-Win/music-managarr/pkgs/container/music-managarr)
(the proxy with `command: metadata-proxy`), so one pull updates both. GitHub
publishes `latest` from `main`; the Dockerfile remains available for local
development and custom builds.

Then:

1. **Plex token.** Plex Web → any item → ⋯ → *Get Info* → *View XML*: the
   URL ends with `X-Plex-Token=…`. Use the server owner's token.
2. **Paths.** Mount the music folder at `/music` (the library is
   `/music/albums`) and a data folder at `/app/data`, side by side on the
   host (e.g. `/srv/media/music` and `/srv/media/app/data`). Set
   `HOST_MUSIC_BASE_PATH` to the folder containing `music/` as Plex sees it
   (`/srv/media`). Point Plex's music library at `/srv/media/music`.
3. **Users.** Create the mapping file (or let Wizarr) and mount its folder
   at `/data/wizarr`:

   ```json
   { "alice": "alice_plex", "bob": "bob_plex" }
   ```

4. **Discord**, **Lidarr** and **lyrics**: see
   [docs/discord.md](docs/discord.md), [docs/lidarr.md](docs/lidarr.md) and
   [docs/fix-metadata.md](docs/fix-metadata.md).
5. **First run.** `CYCLE_ON_STARTUP=false` waits for the first nightly check
   (4:00 until the quietest hour is known); set it to `true` to check every
   user right away on the very first start, or start a cycle by hand (below). Metadata repair starts in dry-run mode
   (`METADATA_REPAIR_DRY_RUN=true`): read its log, then turn it off.

Every setting is listed in [docs/configuration.md](docs/configuration.md).

## Operating it

```bash
docker logs -f musicaio                       # everything; one user: grep 'USER: alice'

# run the nightly check now instead of tonight (within a minute)
docker exec -w /app musicaio python3 -c "import cycle_schedule as c; d = c.load(); d['next_check'] = c.now().isoformat(); c.save(d)"

# one user's cycle right now (0 = admin)
docker exec -w /app musicaio python3 -c "import entrypoint; m = entrypoint.MultiUserManager(); m.validate_configuration(); m.build_worker_plan(); m.run_user_cycle(0)"

# what the library review would do
docker exec -w /app musicaio python3 library_review.py --when end --dry-run
```

CLI tools, inside the container (`docker exec -w /app musicaio …`):

```
python3 cli.py cleanup-albums [--dry-run]
    Tidy the library: every pass of album_artist_merger.py (what
    /clean_library runs); --dry-run only logs what would change.
python3 cli.py download-exportify [csv_file] [target_dir]
    Download every track of a Spotify Exportify CSV.
python3 cli.py clear-db [--force] [--song <path>] [--drop]
    Reset a user's scores, forget one file or folder, or drop the database.
python3 album_artist_merger.py [--pass lidarr|songs|plex|…] [--artist NAME] [--dry-run]
    Run the album reconcile passes by hand.
```

## Project layout

```
├── src/                 the application (copied flat into /app in the image)
├── tests/               pytest suite: fakes only, no network or services
├── docker/entrypoint.sh container entrypoint (Mullvad, then entrypoint.py)
├── docker/arl-auto/     MCP servers for the local AI's Deezer sign-in (optional)
├── docs/                guides
├── Dockerfile
├── docker-compose.example.yml
├── .env.example
└── requirements.txt / requirements-dev.txt
```

| Module | Role |
|---|---|
| `entrypoint.py` | The manager: configuration, Plex tokens, schedule, child processes. |
| `app.py` | `MusicAIAnalyzer` (scoring, discovery sources) and the cycle (`_run_cycle`, `_stage_*`). |
| `taste.py` | Each user's taste from Plex's history, metadata and sonic analysis; which songs fit them; Picked for You. |
| `library_state.py`, `library_review.py` | Probation and soon-to-go state; what stays and what goes. |
| `downloader.py`, `downloader_manager.py` | The download pipeline, `LidarrClient`, the VPN; the shared download lock and Deezer login state. |
| `metadata_proxy.py`, `library_owner.py` | Metadata lookups outside the VPN (downloads stay in it); library files handed to the library's owner. |
| `discord_bot.py`, `link_extractor.py`, `admin_notify.py` | The bot; links → tracks; private notices for the admin. |
| `wrapped.py`, `wrapped_site.py`, `wrapped_web/` | The year in music: each listener's story, and the site it is seen on. |
| `fix_metadata_daemon.py`, `fix_metadata.py`, `metadata_repair.py`, `manual_fix.py` | Daily metadata work. |
| `debug_issues.py` | Manual Fix songs reported to Debugarr; the fixes its local AI or the admin sends back, applied. |
| `audio_id.py`, `lyrics_id.py`, `lyrics_files.py`, `lyrics_sync.py` | Fingerprinting (AcoustID, ACRCloud, audd, Shazam), identification by lyrics, lyrics files, synced lyrics lined up with the singing. |
| `artwork.py`, `text_repair.py` | Cover art; mojibake. |
| `lidarr_catalog.py`, `album_artist_merger.py`, `song_dedup.py`, `plex_refile.py` | Lidarr's catalogue; duplicate albums and songs; albums under the wrong artist. |
| `delete_playlist.py`, `one_star_watcher.py` | The admin's Delete playlist; the admin's one-star deletions. |
| `geo_relay.py`, `spotify_web.py`, `rate_limit.py` | Region locks; Spotify without its API; API rate limits. |
| `ai_playlist_memory.py` | The AI playlists MusicAI made, and the ones their owner deleted: those count against the owner's taste and steer their next AI playlists. |
| `pins.py`, `pinned_playlists.py`, `lidarr_artists.py`, `discography.py` | What listeners pin in Plexamp and what it lacks; the new song a night for a pinned playlist; Lidarr monitoring the pinned artists only; an album's songs and an artist's catalogue. |
| `followed_playlists.py` | The Spotify playlists each listener follows, and which of their songs are downloaded. |
| `explore.py` | A listener's "Explore Different Taste" playlist: a song now and then of a kind of music they have hardly tried. |
| `are_you_sure.py` | A listener's "Are You Sure?" playlist: songs whose stars their listening has contradicted for a long time. |
| `playlist_info.py` | Every playlist MusicAI makes says in its description what it is and how long its songs stay. |
| `playlist_keeper.py` | Songs keep their places in Plex playlists, and every user's ratings, when their files move or are re-filed; playlist songs Plex scans late. |
| `cycle_schedule.py`, `cycle_status.py`, `users.py`, `plex_auth.py`, `paths.py`, `naming.py` | Schedule, each user's cycle stage and result, user mapping, Plex tokens, host ↔ container paths, artist-name parsing. |
| `arl_server.py`, `arl_auto.py`, `cli.py` | The ARL page; the local AI's Deezer sign-in through LiteLLM's MCP gateway; maintenance commands. |

## Development

```bash
python -m venv venv && . venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest
```

The tests never touch Plex, Discord, the network or the AI: they use fakes,
and `tests/conftest.py` points `DATA_DIR` at a temporary folder.

## Design decisions

- **One library, many users.** Everyone shares the files; scores are per
  user, and a song stays if anyone likes it. The admin's deletions (the
  Delete playlist, one star) remove the file for everyone, on purpose, for a household library.
- **Ratings never blacklist.** A star rating is too easy to give by mistake
  to make a song impossible to get back; only deletions the library review
  decides and the admin's Delete playlist blacklist a song.
- **State outside the library.** Probation and soon-to-go are symlinks in
  `DATA_DIR`, not separate music folders: a song never moves when its state
  changes, so Plex keeps its history and Lidarr can manage it.
- **Deletion decided after the night's cycles.** Each user has their own
  scores, and their cycles run one after another; deciding in one user's
  cycle would judge songs on the scores the others had before tonight.
- **Cycles follow listening.** A cycle reads a user's taste again and brings
  new songs, so it runs when they have listened enough to have taught it
  something and to have heard the last batch; a fixed interval would bring
  songs nobody hears, or wait while someone listens every day.
- **The activity gate uses plays only.** Ratings and counts stay in Plex
  forever; only plays count as activity.
- **Lidarr monitors only pinned artists.** "Monitored" means "download
  everything this artist releases", and with the whole library in Lidarr's
  root it would otherwise do so for every artist it recognises.
- **An artist is known by their songs, not their name.** Databases list some
  artists under another spelling or a newer stage name and are full of
  namesakes; the right one is the one who made a song the user likes.
- **Picks by taste group.** Ranked as one list, the songs like the biggest
  kind of music a user likes would take every place, so each group (from
  Plex's genres) has its own seeds, similar artists and share of the picks.
- **Lidarr is album-only.** It has no single-song download, so songs always
  go through deemix, SoundCloud or yt-dlp.
- **Spotify without its API.** The developer API gates the useful endpoints
  behind quotas and premium checks; everything comes from public pages via
  `spotify_scraper`.
- **The AI is allowed to block.** When the local model is down, downloads
  wait; guessing is the one thing the pipeline must not do.
- **Tokens, not passwords.** A token can be revoked without changing the
  password, grants API access only, and works with two-factor
  authentication.
- **Fixed IPs for sidecars.** Mullvad replaces the container's resolver, so
  neighbours are addressed by IP rather than service name.
- **Relay changes are per request and undone.** The tunnel is shared by the
  whole container, so a region-lock workaround lasts one link request.
- **The folder is the album's identity.** Downloaders and metadata sources
  disagree on album names constantly; the album a file is filed under is
  written back into its tags, because that is what Plex groups by.

## Known limitations

- Only Mullvad is supported as the VPN.
- SoundCloud offers no quality choice; whatever the stream has is taken.
- TikTok trending uses TikTok's unofficial public endpoints, which change
  without notice; it is off unless `ENABLE_TIKTOK_TRENDING=true`.
- Shazam refuses datacenter addresses, so a Shazam link is only as good as
  the share caption that came with it.
- YouTube's bot wall follows the exit IP, so a request can still fail when
  every relay tried is distrusted.
- A genuine compilation filed under one artist is credited to that artist,
  not "Various Artists" (the folder decides the album artist).
- Lidarr and MusicAI both write tags; on files Lidarr manages, whichever
  wrote last wins (see [docs/lidarr.md](docs/lidarr.md)).
- A tag edit that leaves a file's size unchanged is not picked up by a Plex
  scan or a track refresh; refreshing the album makes Plex re-read it.
- Some modules have similarly named helpers (`sanitize_filename`,
  `normalize_album_name`, …) with different rules for their callers.
