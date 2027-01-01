# Discord

The bot (`discord_bot.py`) takes song requests and shows the download-cycle
status. One channel (`DISCORD_MAIN_CHANNEL`) is all it needs.

## Setting up the bot

1. Create an application and bot at <https://discord.com/developers/applications>.
   Under *Bot*, turn on the **Message Content** and **Server Members**
   intents (requests are read from messages; the admin is found among the
   members).
2. Invite it with these permissions on the requests channel: *View
   Channel*, *Send Messages*, *Read Message History*, *Manage Messages*
   (it takes request links down and keeps the channel tidy), *Embed Links*,
   *Create Private Threads* and *Send Messages in Threads*.
3. Set `DISCORD_BOT_TOKEN` and `DISCORD_MAIN_CHANNEL` (the channel id; a
   channel name works too). Users are matched to Plex accounts by their
   Discord handle through the user mapping file (see the README).

## The requests channel

The channel keeps two bot messages pinned at its bottom:

- **Getting music**, the guide in three lines: links, `/ai_playlist` and Fix
  Metadata. `DISCORD_GUIDE_NOTE` adds a line of your own at its end, such as
  where the full guide is.
- **The download-cycle status**, under it. It says whether Deezer is signed
  in; when its login has expired, that downloads are paused and who is
  signing in again (the local AI with `ARL_AUTO_LOGIN`, otherwise the admin),
  and that requests sent meanwhile download by themselves
  ([downloads.md](downloads.md#deezer-login-arl)). Every user has a line:
  running (with its stage and the songs so far), waiting for their turn
  tonight, finished (the new songs, by source: requests, your taste,
  trending, popular playlists, album completion), stopped on an
  error, or skipped (and why), and what the last nightly check said about
  them (a cycle tonight, or not yet and why: "12 of 40 plays since the last
  cycle", "no plays in the last 3 days"). Then the library (songs, on
  probation, soon to go; counted every hour) and tonight's cycles while they
  run, otherwise when the next check is. A cycle's errors (a chart that couldn't be read)
  show at its foot for five minutes each.

Each user's cycle writes its stage and result to files of its own
(`cycle_status.py`), so a restart of the bot or of any cycle loses nothing.
The bot reads them every five seconds and edits the message only when what
it shows has changed; an edit notifies nobody. The two messages are posted
again, together, only when a cycle starts or ends while something else (an
AI playlist) sits below them. Besides them, the channel keeps the **AI
playlists made for everyone** (`/ai_playlist` used in the channel, see
[AI playlists](#ai-playlists)). On startup the bot removes everything else
from the channel.

Everything else is private:

- **Requests** go in the requester's own **private thread** under the
  channel, created on their first request and reused after. Only they and
  the admin are in it (plus anyone with *Manage Threads*). Nothing in a
  thread is auto-deleted, so the request history stays. Discord takes a
  thread off the channel list after a week without messages; the bot keeps
  every one listed, without posting anything. The admin, who is in all of
  them, can silence the others' (*Notification Settings → Nothing* in the
  thread): a bot can't set that for someone.
- **Admin notices** — errors, the Deezer ARL expiring (with a link to the
  ARL page, `ARL_PUBLIC_URL`), the Manual Fix to-do note (unless Debugarr
  handles Manual Fix, see [fix-metadata.md](fix-metadata.md#manual-fix-and-debugarr))
  — go in the admin's own thread (a direct message if it can't be opened). Any process
  can queue one (`admin_notify.py`); a changed notice is posted again so the
  admin is notified, and a resolved one is removed.
- **"Which one is it?"** The only search result with your song's artist,
  title, version and length is taken as it is; otherwise the local AI picks.
  Only when it is merely guessing (confidence below `REQUEST_CHOICE_BELOW`,
  0.1), or its pick clearly isn't your song (most of the title's words
  missing, or a length far from the linked video's; a featured artist,
  "ft. …" or "(feat. …)", is not part of the title), does the bot ask you in
  your thread: pick the song from the drop-down list — or **None of them match** — and press
  **Select**. The chosen song is downloaded; *None of them match* tries the
  next source (Deezer → SoundCloud → YouTube, or Deezer → the linked video →
  SoundCloud for a YouTube link), which asks again only if its results are
  just as unclear. Only you or the admin can answer. Without an answer
  within `REQUEST_CHOICE_TIMEOUT_SECONDS` (15 min) the AI's best guess is
  downloaded. The list keeps working across bot restarts. A settled
  question is deleted (the confirmation after Select is visible only to
  you): the thread keeps just the request's result, which says what was
  chosen ("🙋 Your choice"). Requests queued while a cycle runs are
  downloaded by the cycle, which never asks: it takes the best match.
- **A cover** (`covers.py`). When the video you link is a cover — its title or
  channel says so, or it names a soundtrack another artist has the song on and
  its performer released their own —
  and Deezer has the official song, the bot asks which one you want: the
  official song first, covers below it, the one you linked marked. Without an
  answer the official song is taken when the video's own words lead to it (the
  artist it credits, or that soundtrack), else the cover. Say "cover" in your
  message to get the cover without a question.
- **A fan's upload of a soundtrack** ("Example OST 3 - Track 18 - Nocturne"
  from a fan's channel, the soundtrack's song at the video's length) is that
  recording: it is downloaded as the soundtrack's, under its real artist,
  without a question.
- **Slash command replies** are visible only to the person who used the
  command.

## Making a request

- **Paste a link in the channel.** It is taken down at once and handled in
  your thread, which starts with "📨 @you requested: <link>".
- **Paste a link in your thread** to keep even the link out of the channel.
- **`/request link:<url>`** replies with a pointer to your thread and works
  there.

YouTube and YouTube Music, Spotify (tracks, albums, playlists), TikTok,
Instagram and Shazam links are understood (`link_extractor.py`). A link is resolved to artist/title/album (or every
track of a playlist; private and deleted videos of a YouTube playlist are left
out and counted in the reply), each track goes through the download pipeline with
the link's details as context (a "live version" or "Arabic cover" is
honoured), Plex is refreshed, and a playlist becomes a Plex playlist of the
same name, in the playlist's order — unless the playlist is really one album,
in which case the album is enough. The Plex playlist is the requester's
own: it is made as them (the admin's account only for the admin's own
requests), from the downloaded files once Plex has scanned them (up to 3
minutes); without a connection as the requester, the metadata daemon makes it
for them later. Songs Plex shows later are added in their places by the
metadata daemon (`playlist_keeper.py`), and so are songs a later fix files
elsewhere.
Requests are permanent members of the library; they are never on probation.

**A playlist that is an album** (`album_match.py`). A YouTube playlist named
"Zasuh Zexyixq IV: Piano Collection", fourteen videos from a fan's channel
each named only by its track, is that album: its name and its track list say
so. Deezer's albums are searched by the playlist's name. An album is taken
when its name has the playlist's words in any order and at least 70% of the
playlist's songs are on it. A song is a track when their titles agree
("Yduheb Yuuejy" = "Frooaq Yuuejy", "Main Theme" = "Main Theme of Zasuh
Zexyixq IV"), or when they are equally long to within 3 seconds
("Theme of Mexa Orchestrated" = "Theme of Mexa (ensemble)"). A same-named
song of a different length is another recording, unless the video is a
clip under 30 seconds. Each matched song is then downloaded as that exact
Deezer track, with no search, and filed under the album's artist and album;
a song not on the album keeps its own names. Lidarr is not asked, since
Deezer has the album. No Plex playlist is made when the playlist holds at
least 80% of the album. A playlist that isn't an album Deezer has goes to
Lidarr when one is configured. Every playlist song is downloaded
with its own link: a YouTube video comes before searching SoundCloud and is
the recording meant.

**A single video named "Album - Track"**, such as "Zasuh Zexyixq VI Piano
Collections - Qapbo's Theme", is handled the same way (`album_for_song`).
The "artist" it names must be exactly an album's name on Deezer (any word
order), by another artist, and no real artist may go by it: a Deezer artist
of that exact name with 50 or more fans is a band, so "Blue" stays Blue. The
song is then the album's track by title, else the only track as long as the
video to the second ("Qapbo's Theme" is "Piano: Doli", both 3:37), and that
Deezer track is downloaded. When no track fits, only the artist and album
are taken from the album and the linked video is downloaded. Every single
link costs one Deezer search for this.

Every request and its outcome is kept in `DATA_DIR/discord_requests.json`
(`request_history.py`). The bot records how its own attempt went: `completed`
with the file, or still `pending` with the reason. A request still pending is
tried again by the next cycle, which marks it `completed` or `failed`. The bot
and the cycles change the file one at a time, each from what is on disk then.

While a download cycle or a library cleanup is running, requests wait; the
bot says so privately.

## Commands

| Command | What it does |
|---|---|
| `/request link:<url>` | Request a song, album or playlist (handled in your thread). |
| `/library_status` | How many songs the library has, how many are on probation and soon to go, and your recent requests. |
| `/ai_playlist description:<words> [songs]` | A playlist made from your description ("calm piano for studying", "2000s hip hop road trip", "Christmas"), so it shows in Plex and Plexamp. **In your own thread** it is yours alone; **in the requests channel**, where everyone sees it, it is made for everyone: chosen from the taste of all the users, saved on every user's account and posted in the channel, where only you or the admin can delete it (from the channel and everyone's Plex). Only songs the library has, and no copy holds songs its owner rated 1★; asking again with the same words replaces it. See [AI playlists](#ai-playlists). |
| `/pins` | The albums, artists and playlists you pinned in Plexamp and how far each one is; the first time, a link to allow MusicAI to read your pins. See [pins.md](pins.md). |
| `/follow_playlist link:<Spotify playlist>` | Follow a public Spotify playlist: every song in it is downloaded, also the ones added later, and counts as a song you like (as if rated 4★). No Plex playlist is made. Used in the requests channel, it goes to your private thread. See [Followed playlists](#followed-playlists). |
| `/unfollow_playlist playlist:<one you follow>` | Stop following a playlist (it suggests yours as you type); the songs it brought stay. |
| `/clean_library [preview]` | Admin only: tidy the shared library in the background (`album_artist_merger.py`, every pass): one folder per artist and per album, Lidarr's names winning (Lidarr moves its own files), loose files filed, albums matched to Lidarr's, duplicate songs — the same recording by sound — moved to the quarantine folder, Plex's split albums joined. Band names are never split ("Ouzvj, Dojc & Fohi"), different albums are never joined ("The Ytuisfimk 3"), and nothing is deleted outright. `preview:True` only reports what would change. Reports in your thread. |
| `/one_star_delete [on\|off]` | Admin only: whether the admin's one-star rating in Plex deletes the song. Only ratings given after it is switched on count; songs rated one star while it was off stay. Without a choice, shows the setting. |

The admin commands are hidden from members without the **Manage Server**
permission. The server owner always sees them and always counts as admin. If
the admin in `DISCORD_TO_PLEX_MAPPING_ADMIN` isn't the owner, give them Manage
Server, or allow the commands for them under *Server Settings → Integrations*.

## AI playlists

`/ai_playlist` (`ai_playlist.py`) has the local AI fill a playlist from the
library, never from its own memory of songs:

1. It reads the description into filters: the years asked for ("2000s" is
   2000–2009) and the countries it is about, chosen from the countries of the
   library's artists, or a language. The code keeps the songs of albums from
   those years, and the artists of those countries or, for a language with its
   own script (Arabic, Korean, Russian …), the artists whose names or titles
   are written in it.
   For a theme, holiday or occasion ("Christmas", "Halloween", "a wedding") it
   also gives the words its songs and albums are titled with. Every song of
   the library whose title or album has one is offered, and the AI says which
   really are for the playlist (a rap song that mentions Santa is not a
   Christmas song): one yes or no each, which a model answers steadily. Steps
   2 and 3 then only fill up a playlist for an occasion other songs suit too (a party,
   New Year); a Christmas playlist stays as short as the library's Christmas
   songs make it.
2. From what is left it chooses the artists, by number, from a list with their
   genres and countries, in no order: from a sorted one a model takes what
   stands first. It names twice as many as are needed, and the ones the asker
   likes, or would like, most are taken, each kind of music they like
   ([taste groups](taste.md#taste-groups)) getting its share.
3. It says which songs fit, by number, from those artists' song lists (with
   their albums' years and the artists' genres): first from the songs the
   asker has never heard, then from the ones they know. It names twice as many
   as are needed. Other artists are tried when the first have too few unheard
   songs.

**Most of a playlist is new to you.** Eight songs in ten
(`AI_PLAYLIST_NEW_SHARE`) are ones the asker has never heard, the rest ones
they like, spread between them. Of the songs that fit, they get the ones the
taste model predicts they will like most
([taste.md](taste.md#predicting-songs-you-havent-heard)). Words such as "my
favourites" or "only songs I've never played" give just those. Where the
library has too few unheard songs that fit, known ones fill in.

The code puts the songs in playing order: one artist takes at most a third of
a mixed playlist, and the artists take turns, each once a round, so a few big
albums don't crowd out the artists with one fitting song. Every answer is
kept short (`AI_PLAYLIST_MAX_TOKENS`): a model that starts repeating itself
would otherwise hold the AI server for everyone until it ran out of room.

Every number is checked against the lists. When too few songs fit, the reply
says how many it found; when none do, nothing is made. The title is
`AI_PLAYLIST_PREFIX` and the description.

Where it is asked decides whose it is. In the asker's own requests thread
(or anywhere else) it is made from the asker's taste, and goes on their
account. In the requests channel itself it is for everyone: it is made from
what all the users like, or would like, added up ([taste.md](taste.md)), a
song counts as heard when at least half of them have heard it, and the
playlist goes on every user's account, each copy without the songs its owner
rated 1★.

A playlist made for everyone is **posted in the channel** for everyone to
see, with its songs, and it stays (`ai_playlist_posts.py`, recorded in
`DATA_DIR/ai_playlist_posts.json`). Asking again with the same words replaces
the post along with the playlist. Its **Delete** button works only for its
creator and the admin, and asks to confirm: the playlist is then deleted from
every owner's Plex account and the post from the channel. The two stay in
step either way: a post deleted in Discord (by someone allowed to) takes the
playlist from everyone's Plex, and a playlist nobody has in Plex any more
(each person can delete their own copy) takes its post from the channel
(checked every 30 minutes). Asked for in a thread, the reply stays visible
only to the asker.

| Variable | Default | Description |
|---|---|---|
| `AI_PLAYLIST_API_KEY` | `LOCAL_AI_API_KEY` | Key for these requests. Their lists are long (about 20,000 tokens for 1,200 artists), so the model needs a large context; with LiteLLM, a key of its own lets a hook send them to a large model. |
| `AI_PLAYLIST_MODEL` | `LOCAL_AI_MODEL` | Model to ask. |
| `AI_PLAYLIST_SONGS` / `AI_PLAYLIST_MAX_SONGS` | `25` / `50` | Songs when none are asked for / at most. |
| `AI_PLAYLIST_NEW_SHARE` | `0.8` | Share of a playlist for songs the listener has never heard (0 to 1). |
| `AI_PLAYLIST_ARTISTS` | `20` | Most artists the songs are chosen from. |
| `AI_PLAYLIST_ARTIST_SONGS` | `12` | Songs listed per chosen artist, those the asker would like most; more when few artists fit. |
| `AI_PLAYLIST_PREFIX` | `AI: ` | Start of the playlists' titles. |
| `AI_PLAYLIST_TIMEOUT` | `300` | Seconds one AI answer may take. |
| `AI_PLAYLIST_MAX_TOKENS` | `1000` | Longest answer asked for. |
| `AI_PLAYLIST_THEME_SONGS` | `400` | Most songs a theme offers the AI. |

**Your taste, and the playlists you delete.** A playlist asked for in your own
thread is made from your taste as it is at that moment: the songs the model
predicts you will like most come first, the ones you
rated low, keep skipping or had in an AI playlist you deleted are left out, and
the AI is told the kinds of music you like, and the AI
playlists you deleted. Deleting an AI playlist in Plex says it didn't suit you:
once a day MusicAI notices (`ai_playlist_memory.py`), and its songs count
against your taste for every pick after it (unless you rated one 3★ or more or
kept playing it), and so do its artists. A playlist MusicAI deletes or replaces
itself says nothing.

## The year in music

A website where everyone sees their year in music (`wrapped.py`,
`wrapped_site.py`), with a link of their own and their Plex account. It is told
as a full-screen story with their own songs playing: minutes, the song and the
artist of the year, top songs, artists and albums, the year month by month, the
hours they listen at, their longest streak, and what kind of listener that
makes them. It ends with a picture to share. Tap to go on, tap the left edge to
go back, hold to pause.

In December the bot sends every listener their link once, in their own private
thread.

- **The year** is drawn from Plex's play history, which also holds what a
  phone played offline and synced later. A song that has since been moved is
  found again by its names; a deleted one counts with its name. It is redrawn
  every day until January 2, so what stays covers the whole year. Someone with
  fewer than `WRAPPED_MIN_PLAYS` plays gets none. Links are sent between
  10:00 and 21:00.
- **The link is the key.** It ends in 43 random characters, and it is the only
  way in: the site's bare address, or any other, answers an empty "not found".
  Everyone's link is different, each year's too, and an old one keeps opening
  its year. Deleting a person's `key` from `DATA_DIR/wrapped/wrapped.json`
  retires their link; a new one is made at the next round and replaces it in
  the message they were sent.
- **Signing in** comes after, and happens on plex.tv: a link opens only for the
  Plex account it was made for. MusicAI sees no password, and keeps only which
  account signed in, in a signed cookie (60 days).
- **Setting it up:** point a reverse proxy at port `8890` of the container and
  set `WRAPPED_PUBLIC_URL` to its address, with https. The links are in its
  access log, so turn that off. The bot opens a link itself before sending it,
  and waits until it works. Without an address there is no wrap-up.

| Variable | Default | Description |
|---|---|---|
| `WRAPPED_PUBLIC_URL` | — | The site's address, e.g. `https://wrapped.example.com`. |
| `WRAPPED_PORT` | `8890` | Port it is served on, inside the container. |
| `WRAPPED_MIN_PLAYS` | `10` | Fewest plays in the year for a wrap-up. |

Pages, their keys, the songs' clips and who was sent theirs are kept in
`DATA_DIR/wrapped/`.

## Settings

| Variable | Description |
|---|---|
| `DISCORD_BOT_TOKEN` | Bot token; empty disables the bot. |
| `DISCORD_MAIN_CHANNEL` | Requests channel id (or name). |
| `DISCORD_ENABLED` | `true`/`false`. |
| `DISCORD_TO_PLEX_MAPPING_ADMIN` | Which mapping entry is the admin (`discord_handle:plex_username`, or one name); the first entry otherwise. |
| `ARL_PUBLIC_URL` | Address of the ARL refresh page, linked in the admin's alert. |
| `DISCORD_GUIDE_NOTE` | A line added at the end of the pinned guide. |

The bot keeps its state in `DATA_DIR`: `request_threads.json` (each user's
thread), `discord_requests.json` (request history), `admin_notices.json` and `request_choices/` (open
"which one is it?" questions).

## Followed playlists

`/follow_playlist` (`followed_playlists.py`, `discord_bot.follow_playlists`)
follows a public Spotify playlist for the listener. The link is read at once:
a broken link or a private playlist gets a message in their private thread
that it can't be followed, which deletes itself after two minutes. Used in
the requests channel, the command answers only the listener and everything
else goes to their private thread, opened if they have none.

Every 15 minutes the bot downloads the songs still waiting, one at a time,
while no download cycle needs the downloader and Deezer's sign-in works;
every `FOLLOW_PLAYLIST_CHECK_HOURS` (12) it reads each playlist again for new
songs. A song not found after five tries is given up. Songs a playlist drops
stay. No Plex playlist is made: the songs join the library, never on
probation, and each counts in the listener's taste as one they rated 4★
(`taste.FOLLOWED_LIKING`) while they don't skip it more than they play it.

The list of what they follow, with how many songs are downloaded and still
to go, is pinned as the last message of their private thread: edited in
place, and posted again at the bottom after anything else is said there.
`/unfollow_playlist` stops one; the list goes once they follow nothing.

