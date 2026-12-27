# Fixing metadata

`fix_metadata_daemon.py` runs next to the download cycle, on its own
schedule (`FIX_METADATA_INTERVAL_SECONDS`, one day by default), because a
cycle may run only once a month. Each run:

1. processes every user's **Fix Metadata** Plex playlist: a user drops a
   mistagged song in it, and it is identified, retagged, refiled and taken
   off the playlist (`fix_metadata.py`);
2. scans the library for songs with an unknown album (or the placeholder
   "Miscellaneous"), an unknown artist, or a Various Artists album without a
   track artist, and repairs them from Lidarr first, then by audio
   fingerprint (`metadata_repair.py`). The same scan repairs mojibake and
   malformed names (an unclosed bracket, a video title's " | " in an
   artist), fetches missing artwork and finds albums Plex files under the
   wrong artist. A tagged album is only kept when the identified song's
   sources name the same album *and version*: "RISE (instrumental)" is not
   "RISE" for the song with vocals;
3. puts whatever neither could identify in the admin's **Manual Fix**
   playlist, removes songs from it once they are complete, and keeps one
   short notice about it in the admin's Discord thread (`manual_fix.py`).
   Every user has their own Fix Metadata playlist, but Manual Fix is the
   admin's alone: a song another user flagged that can't be fixed goes only
   there (it leaves the user's Fix Metadata, and they never get a Manual Fix).
   With Debugarr configured, each song is also handed to its local AI first
   (see [Manual Fix and Debugarr](#manual-fix-and-debugarr));
4. reconciles albums with Lidarr: folds second copies of an album into
   Lidarr's version, removes duplicate songs and merges albums Plex split in
   two (`album_artist_merger.lidarr_reconcile`);
5. tops up every user's **Picked for You** playlist, on their own account:
   library songs they haven't heard that sound like the ones they love, in the
   places of those they have listened to; and looks for a song for their
   **Explore Different Taste** playlist, of a kind of music they have hardly
   tried ([taste.md](taste.md)).

Each job keeps its own last-run time in `DATA_DIR/fix_metadata_last_run_<key>.json`,
so a restart only runs what is due. `METADATA_REPAIR_DRY_RUN=true` (the
default) makes steps 1–3 log what they would change and skips the users'
playlists; set it to `false` to repair. `MERGER_DRY_RUN=true` does the same
for step 4.

## Manual Fix and Debugarr

With `DEBUGGARR_URL` and `DEBUGGARR_API_SECRET` set, every song that lands in
Manual Fix is reported to [Debugarr](https://github.com/Epik-Win/debugarr) as
an issue (`debug_issues.py`), and the notice in the admin's Discord thread is
not used. The songs of one pass go in one batch, which Debugarr works through
as one task. The issue says what is missing or wrong, what MusicAI tried, and
carries the evidence: Plex's names, the file's tags, folders and length, what
fingerprinting heard, and what Deezer and Lidarr list under the song's names.
Its fix is the song's artist, album and title, starting from the names Plex
shows (what Manual Fix checks); the file's own names are part of the evidence.

Debugarr's local AI fills them in from that evidence only: every value must
appear in it. MusicAI then checks the answer before writing anything: Deezer
or Spotify must list that song by that artist within a few seconds of the
file's length (or, for a song that exists nowhere else, the artist's own
upload must), on that album or one Lidarr lists for the artist. A confirmed
answer is written like a Fix Metadata fix (tags; a file Lidarr owns stays in
Lidarr's folder, a song Lidarr knows gets its folder and naming; cover; Plex
refresh). It counts as fixed, and the song leaves Manual Fix, once Plex shows
the new names. Plex decides a local album's artist once and keeps it whatever
the tags say later, so when Plex still shows the old artist ten minutes after
the fix because it keeps the song's album under an artist the tags don't name,
that album is re-filed (below) and Plex gets another hour. If Plex still shows
the old names an hour later, the fix failed and the admin is told what Plex
shows (and why the album couldn't be re-filed, if so). An answer that fails is given back to the AI
once, with why.

The admin hears nothing while the batch is being worked through. Once every
song in it has an outcome, Debugarr sends one private message about the whole
batch: what was fixed, and each song that needs the admin, with why.
Choosing a song from the menu under that message shows everything known and
tried about it, with a link to the song in Plex, and buttons to set its names
(MusicAI writes them as given), retry with a hint, or mark it done, which
takes the song off Manual Fix. Later changes edit that message; it is not
sent again. The replies `!bug show <code>`, `!bug set <code> artist="…"
album="…" title="…"`, `!bug retry <code> <hint>` and `!bug done <code>` do
the same. A hint gets
evidence looked up before the AI tries again: the names it quotes ("this song
is called \"…\"") are searched on Deezer, alone and with each artist the
song is filed under, the closest to the file's length first, and for the
first few MusicAI checks whether what is sung in the file matches their
lyrics (LRCLIB). An answer is confirmed by a catalogue listing the song at the
file's length, or by one listing it up to 15 seconds off when the file's sung
words match the song's lyrics (another edit of the same song). Missing covers
and wrong recordings come straight to the admin, since there is nothing for
the AI to fill in. A song that leaves Manual Fix another way closes its
issue, and the message is removed once none of its songs needs the admin. Fixes are picked up on every poll of the daemon
(every few minutes), not only once a day; nothing is reported in a dry run.

## Identifying a song

A fingerprint answer is evidence, not truth. The rules, in the order they
apply:

- **The ISRC first.** deemix writes the recording's ISRC. A wrong fix can
  rewrite the names but leaves the ISRC, so Deezer's track for that ISRC,
  when its length matches the file, names the recording.
- **Several slices, majority vote** (`audio_id.identify_by_votes`): Shazam
  on three or four 20 s slices, ACRCloud on two, AcoustID on the whole file.
  One sample often matches an intro or a sampled beat. Two or more agreeing
  votes confirm an answer; a lone vote is a suggestion.
- **Lyrics when nothing knows the audio** (`lyrics_id.py`). Whisper
  transcribes up to three 45 s clips. With fewer than 12 real words (an
  instrumental, or Whisper's "thanks for watching" hallucinations) nothing is
  searched. Up to eight distinctive sung lines are searched on Genius
  (`GENIUS_ACCESS_TOKEN`), and only when Genius finds nothing on SearXNG
  (at most 3 searches a song, `LYRICS_ID_SEARCHES_PER_DAY` a day, 15 s apart,
  none for an hour after SearXNG reports its engines suspended). Each
  candidate's lyrics come from LRCLIB and are compared run by run with what
  was heard: the best must cover 25% of the heard words and lead the next
  by 10 points. A match within 6 s of the file's length counts as two votes.
  When no lyrics can be compared (LRCLIB lacks them; Genius's API has none),
  Genius's top result for a sung line whose own title is sung at least twice
  — the only such song — is an unconfirmed suggestion, with Genius's album
  (else the title, as a single) and song art. The daily repair only shows it
  in Manual Fix; a song someone put in **Fix Metadata** gets it applied when
  it has no artist and its own name agrees ("Unidentified – Unknown ♫Rain♫"
  becomes Gipfwioxu – "Rain").
- **Manual Fix keeps a song** until its names change from the ones it was
  handed over with (or, handed over for missing artwork, until it has some):
  complete-looking names aren't proof of a fix — a doubtful artist is complete.
- **Re-uploads.** An answer with the file's title under an alias nobody
  follows, when the tagged artist is a real act, is a copy of the same
  audio, not a correction. Censored spellings compare letter for letter
  ("Sh*t" = "S**t").
- **The file's tags are the current names** (`known_meta`), not Plex's
  (Plex can keep a wrong artist). Placeholders ("Miscellaneous", "Unknown",
  an album repeating the artist) count as blanks; a missing title comes from
  the file name ("Artist - Title (Official Video).mp3"). An artist tag
  holding "Artist - Title" is split; a title naming another act gives the
  artist when Deezer lists the song by that act; a title repeating the
  artist as a prefix loses it; a rights-society suffix ("Name (BMI)") is a
  songwriter credit, not an artist.
- **The audio before the names** (`_replace_wrong_audio`). The names can be
  right while the audio isn't the song: a music-video rip with its intro, a
  truncated download, or another recording entirely. The true recording is
  Deezer's release of the title by the artist (most played first, skipping
  radio specials, commentary, karaoke and re-recordings the tags don't
  name), or the artist's own upload for songs only on YouTube. A file more
  than 5 s off is replaced by it, and the old file goes to
  `DATA_DIR/fixmeta_quarantine/replaced_audio/`. When the downloaded release
  is as long as the file although its listing says otherwise (listed 181 s,
  delivered 188 s), the listing is what's off: the file is the true recording
  and keeps its audio. If the download fails, the song goes to the admin
  untouched: the services' names for the wrong audio are never written
  instead. Talk, interview and trailer videos never count
  as a recording, and a version must be the same version, remixer included;
  a part must be the same part ("Pt. B" is not "Pt. C", "Pt. I" is "Pt. 1").
  A longer file in which the services hear other parts of the same piece
  (Pt. A and Pt. B in one upload) is the whole piece or a medley: its audio
  stays.
- **Junk answers are dropped:** an artist containing the song's own title is
  a cover upload's name.
- **The answer that fits the tags goes first.** When a service confirms the
  names, only what is missing is filled; a second service naming another
  song is a disagreement.
- **Sampled beats.** Votes for another song are a sample when the tagged
  song is released at the file's length and theirs is not (the other song's
  length comes from its ISRC or ACRCloud).
- **One unrelated vote loses to a same-length release** of the tagged song
  (or the artist's own upload) within 3 s.
- **An unrelated song from one service alone goes to the admin** as a
  suggestion, unless it is the same song under other names (artist and title
  swapped) or a second service agrees on the title.
- **Artist.** One act's name stays whole when Lidarr or Deezer know it
  ("Ouzvj, Dojc & Fohi" is not "Ouzvj"); otherwise the first credited artist.
  An act that now releases under a shorter form of the tagged name is
  written under it ("PFZ Pizhia" → "Pizhia"), unless the tagged name is a
  known act itself.
- **Title.** The tagged one is kept when a service returned it exactly
  (services shorten long titles). A featured credit the tags don't have is
  not added.
- **Album**, in order: the tagged album when any source names it; one Lidarr
  confirms as an official, non-compilation release; Deezer's first listing
  of the same song at the same length; then the fingerprint services'
  albums. "(Remastered 2009)" is dropped. With no album nothing is written:
  the song goes to the admin with what was identified. The local AI may only
  choose among found albums, never name one of its own.
- **YouTube-only singles** that nothing contradicts (a song on probation, or
  an album tag that is a video title) are filed as `Artist/Title/Title.mp3`.
  A rip nothing identifies is proven by the video it came from: the same
  title word for word and the same length to the second; its uploader is the
  artist for channels that make their own content, but not when the title
  names the performer (a concert or a label's upload).
- **A flagged song always has something wrong.** When the names hold, the
  rest is checked against the release — its own title and album, the
  artist's current name, the cover — but only for a recording proven to be
  the song. If everything matches, the admin is told so.

**Heard whole.** Shazam and ACRCloud hear slices; AcoustID compares the whole
file. When it matches a recording of the file's own length with a score of at
least 0.8, under a name more than one person submitted, that recording is the
song, whatever a slice suggests and even if a YouTube channel uploaded it
under the tagged names: an upload proves who uploaded a song, not who made it.
Only a service confirming the tags, or a release under the tagged names at that
length, outweighs it. The artist is written the way the library already does
(MusicBrainz lists a Japanese composer in Japanese; the library's folder may be
in Latin letters), and a cue released under a catalogue number keeps its usual
name in brackets: "AB_12 (The Duel Theme)".

## Artwork

`artwork.ensure_artwork` runs on every fix. It embeds a folder cover in the
file (so the art survives a move), or fetches one, in order: a cover link
from an answer naming these very names, the Cover Art Archive's cover of the
file's own MusicBrainz release, Deezer, iTunes, Spotify, the album on
Deezer, YouTube Music's song entry, the artist's own SoundCloud upload, and
the YouTube video thumbnail (letterbox trimmed, centre square). A result
counts only if the title, its version labels, a part number and the artist
match, within 30 s of the file's length; a service's no-cover placeholder is
no cover. The art is saved as `cover.jpg` (which Plex uses most reliably for
an album) and embedded. When a fix changes a song's identity, its old cover
is replaced, or removed when none is found. A song nothing has a cover for
goes to Manual Fix.

Text is repaired too: a reply decoded with the wrong charset is read as
UTF-8 (`audio_id._json_utf8`), and mojibake already in the library
("MontrÃ©al") is reversed (`text_repair.fix_mojibake`).

## Filing

Every song lives in `albums/`, Lidarr's root folder (`fix_metadata._file_away`):

- a file Lidarr owns stays where it is; if a fix finds it is another song, it
  moves out so Lidarr sees its track missing;
- a song Lidarr knows gets Lidarr's folder, naming, titles and track number,
  and Lidarr rescans the folder to take it;
- otherwise the song joins the album the artist already has under its own
  spelling, or goes to `Artist/Album/Title`;
- a folder a fix empties has its leftover cover set aside in
  `DATA_DIR/fixmeta_quarantine/leftover_art/`, so no empty album stays in
  Plex;
- a move carries the song's probation/soon-to-go state and its lyrics file;
- the song keeps its places in every user's Plex playlists: Plex sees a moved
  file as a new song and drops the old one from its playlists, so the daemon
  notes everyone's playlists before its daily work and, once Plex has scanned
  the new file, puts the song back after the song it followed
  (`playlist_keeper.py`; a song Plex never shows is given up after 3 days).
  Fix Metadata, Manual Fix, Delete and Soon to go are MusicAI's own and left
  alone.

Fixes write the album artist too (Plex lists a track under it) and refresh
the track, album and artist in Plex.

## Albums under the wrong artist

Plex decides a local album's artist once, from the file that created it,
and keeps it: re-tagging or moving the files doesn't move the album. And
Plex doesn't file a song whose artist is missing or "Unknown" under an
unknown artist — it attaches it to some real one, which fills a few "sink"
artists with unrelated albums. So a song nothing can identify is tagged
**Unidentified** (grouped where the admin sees it, and still looked up
again).

`plex_refile.py` finds local albums whose Plex artist none of their files
credit; Plex's own spelling of the act (its name in another language, as
close as Fix Metadata accepts) is not misfiled. An
artist holding misfiled albums from two or more artists is a sink: those
albums are re-filed. An album whose files name nobody is looked up song by
song. A single stray album is fingerprinted to decide which side is wrong.

**Mixed albums.** Plex may also show songs of other albums in an album. A song
is misplaced when its folder and its album tag agree on another album than the
one Plex names; another edition or spelling of the same album is not another
album, and a song whose folder and tag disagree is left alone. Only the
misplaced songs are re-filed, each of them once. Plex may put them straight
back: it matched the album online to the one the songs are from (a single to
the album it is on) and joins albums with the same match. They are then
re-filed once more, and the album they leave loses that match meanwhile.

**Shared artist entries.** One artist entry in Plex may hold two artists'
songs: it is matched to one of them and named after the other, so one stray
song renames a whole discography. The smaller group of songs is re-filed; when
they come straight back, the entry is theirs and the other group is re-filed
instead. Plex then refreshes the entry and gives it its own name. When Plex
files both groups there again, the entry at least gets the name of the artist
Plex matched it to (whose picture and biography it shows). Songs that
credit the entry's artist (a guest, an orchestra) belong there, and two artists
on one album stay together. Each entry is tried once.

Re-filing moves the files into a hidden staging folder (with a
`.plexignore`), lets Plex drop the old items, and moves them back so Plex
files them by their tags; every account's ratings are put back, each song
goes back to its place in every playlist it was in (`playlist_keeper.py`),
and the old added dates are restored. Play counts are not replayed: Plex can
only add a play as made now, which the taste profile would read as recent
listening (it finds the song's earlier plays in Plex's history by its
names). It only re-files with `PLEX_REFILE_ENABLED=true`; otherwise it
reports.

**Ratings survive every fix.** A fix that moves a file (Lidarr's folder and
naming, an album merge, a re-file) makes it a new song to Plex, which keeps
no ratings across. Before a pass that moves songs, the daemon notes every
user's ratings along with their playlists; a moved song's ratings are put on
its new item, as each user, once Plex knows the file (`playlist_keeper.py`).

A song handed over to Manual Fix is compared with what Plex showed when it
was handed over, not with its label: a song Plex files under another artist
is labelled with its tags' artist, and comparing that label with Plex would
close and report it again every day.

## Duplicates

**Albums** (`album_artist_merger.lidarr_reconcile`): every album folder is
fuzzy-matched to a Lidarr album (punctuation, brackets and a year suffix
ignored; the folder name must agree as well as the tags; titles with
different numbers never match). Tracks of a matching copy move into
Lidarr's folder with its naming. A song of a soundtrack or compilation filed
under the artist who sings it ("Singer/The Film: The Album/") goes to the
album's artist's folder when exactly one Lidarr album of that title, of any
artist, has the song at the same length (within 3 s) and Lidarr already has
songs of that album: the song joins them, and never starts the album under
another name (an artist Lidarr lists in another script, for example). Albums Plex split are merged into the item
in Lidarr's folder: albums of the same Lidarr album or the same title, and
albums of one artist whose songs all sit in one folder, whatever Plex titled
them. An album that also holds songs of another folder isn't merged this way,
as that would mix two albums. Loose audio in the root of `albums/` is filed into
`Artist/Album/` first.

**Songs** (`song_dedup.py`): the same recording filed twice — artist and
title match, version labels match ("Live", "Remix", "Acoustic" … are other
songs), lengths within 3 s, and Chromaprint fingerprints agree (≥ 0.80).
The copy that stays: Lidarr's, then the better quality group, the higher
bitrate, the older file. Files Lidarr owns are not removed, with one
exception: an **album that only repeats another**. Lidarr lists some albums
twice (the full album, and an undated edition of it), and a compilation may
have two songs here that are also on the complete album. When Lidarr isn't
asked to complete it (not monitored, songs missing) and every song of it here
is, as the same recording, on one album with more songs, its files go, whole
or not at all, and Lidarr forgets them. A monitored album stays: Lidarr would
download it again.

The copy that stays takes the removed one's places in playlists, and each
user's rating of it when they gave the kept copy none. Removed copies
go to `DATA_DIR/merge_quarantine/<stamp>/` with their original path. Don't
rate one copy one star to remove it: Plex keeps ratings per song, not per
file, so every copy gets the rating.

## Lyrics files

MusicAI writes each song's lyrics next to it (`lyrics_files.py`): synced
lyrics as `<song>.lrc`, plain ones as `<song>.txt`. Plex shows them with
*Prefer local metadata* on. They come from [LRCLIB](https://lrclib.net), looked
up by the song's own tags: LRCLIB's exact match (the same artist, title and
album, length within 2 s), else a search result with the same artist and
title and a length within 3 s. Audio files are never rewritten.

- A download gets its lyrics right away.
- Once a day the metadata daemon looks up songs that have none yet, at most
  `LYRICS_PER_PASS` a day, songs never asked first. Plex reads a lyrics file
  added to a song it already has only when the album's metadata is refreshed,
  so the daemon refreshes those albums afterwards. A song LRCLIB has nothing for is asked again after
  `LYRICS_RETRY_DAYS`; an instrumental gets no file. What was asked is kept in
  `DATA_DIR/lyrics_lookups.json`.

**Synced lyrics that line up** (`lyrics_sync.py`). LRCLIB often holds
several records of a song whose timings differ (one starts its first line at
2.7 s, another at 8.85 s), and names and length can't tell them apart. After
the lookups, the daily pass checks up to `LYRICS_SYNC_PER_PASS` songs' `.lrc`
files, the newest first, each once (again when the file changes). Whisper
(`WHISPER_URL`, phrase timestamps only) transcribes three 28-second clips of
the song; each sung phrase is matched to the lyric line near it with the most
words in common, and a version's offset is the median of phrase start minus
line time. The song's own file and every fitting LRCLIB record are measured:

- the file lines up (within 1 s): nothing changes;
- an LRCLIB record lines up: it is written instead;
- the best is consistently early or late (at most 8 s): its times are shifted;
- the words match but no timing agrees: the lyrics are kept as plain text
  (`<song>.txt`), since wrong timing is worse than none;
- Whisper can't make out the words (another language, unclear vocals) or
  can't be reached: the file stays as it is.

A version is only written when it matches at least a third of what is sung,
so one holding half the song's lyrics isn't taken for lining up. What was
checked is kept in `DATA_DIR/lyrics_sync.json`.

MusicAI moves and deletes the lyrics files with their songs. A lyrics file
put there by hand (from LRCGET, for one) is kept: a song that has one is not
looked up (its timing is checked like any other).

## Settings

| Variable | Default | Description |
|---|---|---|
| `FIX_METADATA_INTERVAL_SECONDS` | `86400` | How often each job runs. |
| `METADATA_REPAIR_DRY_RUN` | `true` | Log only; `false` to repair. |
| `METADATA_REPAIR_MAX_TRACKS` | `100` | Library tracks repaired per run (bounds fingerprinting API use). |
| `PLEX_REFILE_ENABLED` | `false` | Re-file albums under the wrong artist instead of reporting them. |
| `MERGER_DRY_RUN` | — | `true`: the album reconcile only reports. |
| `ACOUSTID_API_KEY`, `ACOUSTID_USER_KEY`, `ACRCLOUD_ACCESS_KEY`, `ACRCLOUD_ACCESS_SECRET`, `ACRCLOUD_HOST`, `AUDD_API_TOKEN` | — | Fingerprinting services. |
| `LYRICS_ID_ENABLED` | `true` | Identify by sung lyrics when fingerprinting finds nothing. |
| `GENIUS_ACCESS_TOKEN` | — | Genius API client access token. |
| `LYRICS_SYNC_ENABLED` / `LYRICS_SYNC_PER_PASS` | `true` / `300` | Line synced lyrics up with the singing ([Lyrics files](#lyrics-files)): on or off, songs checked per day. |
| `LYRICS_ID_SEARCHES_PER_DAY` | `30` | SearXNG searches allowed per day. |
| `WHISPER_URL`, `SEARXNG_URL` | — | Whisper (`/v1/audio/transcriptions`) and SearXNG; unset, containers named `litellm` (port 4000) and `searxng` (8080) are looked up on the Docker network. |
| `WHISPER_MODEL` | `whisper-1` | Transcription model; a large Whisper (large-v3-turbo) hears singing over loud music that small ones miss. |
| `LYRICS_ENABLED` | `true` | Lyrics files from LRCLIB for downloads and, daily, for the library. |
| `LYRICS_PER_PASS` | `1500` | Songs the daily pass looks up lyrics for. |
| `LYRICS_RETRY_DAYS` | `30` | Days before a song LRCLIB had nothing for is asked again. |
