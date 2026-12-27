# Pins: complete an album, get an artist's catalogue, grow a playlist

Plexamp (4.75 and later) pins things to the top of its Home: open an album or
artist, tap **⋯** and choose **Pin to Home**. MusicAI reads those pins
(`pins.py`) and acts on three kinds:

| Pinned | What happens |
|---|---|
| An album | The songs it lacks are downloaded. |
| An artist | Everything they released is downloaded: albums, EPs and singles, and new ones as they come. |
| A playlist | It gets one new song a night that sounds like it, and its songs are kept. |

Pinned songs and stations are left alone.

`/pins` in Discord shows what you have pinned and how far each one is.

## Who can be read

Plex keeps each listener's pins in their own plex.tv account (the setting
`Pins`), not on the server. The server owner's are read with `PLEX_TOKEN`.
Everybody else's are read only once they allow it: the first `/pins` gives
them a link to sign in at plex.tv.

Plex has no permission smaller than the whole account, so that is what the
sign-in grants. MusicAI only reads the pins with it, never sees a password,
and checks that the account is the one the listener is known by; any other
account's access is given back at once. The access is kept in
`DATA_DIR/pins_access.json`, readable by its owner only. **Stop reading my
pins** under `/pins` gives it back to Plex and forgets the pins (tried again
until Plex confirms it); the listener can also remove "MusicAI pins" under *Authorized Devices* in their Plex
account.

## How an album is completed

The pins are read every `PINS_CHECK_MINUTES` (15). The album's songs come from
the Deezer release of the same artist and title that has the songs already
here; since the listener chose the album, one song in common is enough when
the title is the same. The missing ones are downloaded in the background, one
at a time, while no download cycle needs the downloader and Deezer's sign-in
works. A song not found after three tries is given up. Once a day the album is
looked at again.

A song that was downloaded once is not asked for again: delete one from a
pinned album and it stays deleted.

## How an artist's catalogue is downloaded

1. **Lidarr first.** The artist is monitored with all their releases, and
   those missing songs are searched for: whole albums, in better quality
   ([lidarr.md](lidarr.md#pinned-artists)).
2. **Then MusicAI.** After `PINS_LIDARR_HOURS` (24), or at once when Lidarr
   doesn't have the artist, MusicAI gets what is still missing: the songs of
   the artist's albums, EPs and singles on Deezer, each song once, under its
   album rather than its single, at most `PINNED_ARTIST_SONGS` (500).
   Compilations and live, sped-up, instrumental and other versions are left
   out.

The artist is recognised by the songs the library has, not by name alone, so a
namesake's music isn't downloaded.

Pinned albums go before pinned artists, and the pin with the fewest downloads
goes next, so a long catalogue holds nobody up. Everything waits while less
than `PINS_MIN_FREE_GB` (50) is free.

## How a playlist grows

Once a day, from `PINNED_PLAYLIST_HOUR` (3) on, each pinned playlist gets one
song the library doesn't have (`pinned_playlists.py`). A newly pinned one gets
its first at once.

**Which song.** Eight songs of the playlist, by different artists and other
ones every day, are looked up in YouTube Music's song radio and Deezer's
artist radio. The song most of them lead to is downloaded; when it can't be
found, the next one, three at most. Left out are blacklisted songs, artists
the listener rates low or keeps skipping, the last three artists added, and
live, sped-up and other versions.

**Where it goes.**

| Pinned playlist | New songs go in |
|---|---|
| One MusicAI made: an AI playlist, a copy of a linked one, "You Might Like", "Picked for You", "Trending Now for You", "Explore Different Taste" | The playlist itself, at the end. |
| One you made, or a smart playlist | A playlist of their own, "More like *name*". Yours is never changed. |
| Delete, Fix Metadata, Manual Fix, Soon to go, Are You Sure? | Nowhere: MusicAI works with these. |

The song appears once Plex has scanned it. Take it out again and it never
comes back, nor does anything by its artist in that playlist. A song MusicAI
added is on probation like every pick, and says nothing about your taste until
you listen to it. Pin a "More like" playlist by itself and it grows from its
own songs.

**What is kept.** While a playlist is pinned the library review deletes none
of its songs. Smart playlists, and the ones whose songs come and go by
themselves, keep nothing.

## What else a pin does

- **Its songs stay.** While an album or artist is pinned, the library review
  deletes none of its songs. The admin's Delete playlist still does.
- **It counts in your taste.** A pinned playlist changes nothing here. An album or artist you pinned and haven't rated
  counts as one you rated 5★ ([taste.md](taste.md)).

Unpinning stops the downloads and Lidarr. The songs already here stay, and are
judged like any other from then on. When Plex can't be asked, nothing changes:
only an answer from Plex says that a pin is gone.
