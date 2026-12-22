# Plan: v2 library format and incremental scans

Status: scanner 3.0.0 implements its part (steps 1 to 3 of Order of work).
Each of the other programs has a plan of its own in its repository (see Plans
per repository). Updated 2026-12-22.

## Summary

Format v2 replaces the flat track list with albums that own their tracks and
a separate artist map that albums and tracks point to. That handles collabs
and various-artist albums without copying data. It is a hard break: scanner
3.0.0 writes only v2, node-mp3stream 7.0.0 depends on it, and MusicDBCore and
JSMusicDB read only v2. Incremental scans skip tag parsing for folders whose
files have the same size and mtime as last time. That matters most over SMB,
where every tag read goes over the network.

## Decisions

| Topic | Decision |
| --- | --- |
| Track `id` | Uniquely identifies a track. Becomes a 16-character hash of the same tag keys; old IDs convert to new ones, so saved plugin data keeps working. Not a MusicBrainz ID (see Track IDs). |
| Where it runs | Usually on the NAS next to the music. From a desktop the music is on an SMB share; that is probably the most common setup for other users. |
| Shared output | A scan on the NAS and a scan from a desktop over SMB write to the same destination folder, so they share the output and the state file. |
| Library size | 32,543 tracks, 2,431 albums, 476 artists (the maintainer's collection). |
| Compatibility | v2 only, no v1 output. Tied to a major version of node-mp3stream; JSMusicDB tells users of an older server to update. |
| MusicDBCore | Reads only v2, and becomes slim and fast. |
| Compression | Left to a reverse proxy in front of node-mp3stream. |
| MusicBrainz IDs | Owned by the scanner: from tags, else a lookup by name that runs automatically after every scan. `--lookup-only` runs just the lookup. |
| art-downloader | Only downloads missing art. Artists need an ID; albums without an ID still get a name-based art search. It reads the file and never writes it. |

## Format 1, which v2 replaces

Scanner 2.x wrote this, and every consumer still reads it.

- `node-music.json` was one flat array with one object per track. Album fields
  (album, albumartist, year, albumgain, MusicBrainz IDs) are repeated on every
  track.
- Each record was written with `indent=2`. At about 694 bytes a track, the
  maintainer's collection is roughly 22.6 MB (estimate from the README sample).
- `id` is base64 of albumartist + album + disc + number + title + type. It
  survives a file move, it changes when the file is retagged, and it is about
  69 characters long. A track with neither an artist nor an album artist gets
  no `id`.
- `modified` is the mtime of the track's folder, not of the file.
- `--only <folder>` rescans the named folders and keeps the previous records
  for everything else. node-mp3stream uses it after an upload.
- Cue sheets are resolved inside one folder: a `FILE` falls back to the only
  audio file in the folder, and sibling sheets number the discs.

## How consumers use format 1

| Consumer | Use |
| --- | --- |
| node-mp3stream | Runs the scanner (`node_modules/scanner.py`, pinned to 2.5.2) with `--only` after uploads. Serves `node-music.json` as a static file, with no compression. Never parses it. Matches the exact name `/node-music.json` to send `max-age=0`; any other file gets a one-year immutable cache. |
| MusicDBCore | Reads a flat array (`parseLine`) or a legacy `{ tree }` shape (`parseTree`). Builds artists keyed by escaped sort name, albums keyed by `artist\|album`, tracks keyed by `id`. `normalizeSource` reconciles old and new scanner fields. `Track.toJSON()` returns only the `id`. |
| JSMusicDB | Fetches `/data/node-music.json` after sign-in. Reloads when the service worker reports an update to a URL containing `node-music.json`. Looks tracks up by `id` (`mdb.tracks[id]`, `getTrackById`). |
| Plugins | `tracksByIds` turns saved IDs back into tracks. The starter plugin stores track IDs, paste-playlist takes ID lists, the lyrics plan uses `/api/lyrics/{trackId}`, webhook-scrobbler sends `id`. |
| art-downloader | Reads the file only: no MusicBrainz lookups (commit 61b160b) and no writes back (commit db3916a). Downloads art and uses `path` to find each album's folder for `cover.*`. |

## Format v2: albums own tracks, artists are referenced

A strict tree of artists → albums → tracks doesn't work, because only one of
those two links is a clean parent and child.

- **Album → track is one-to-many.** Every track belongs to exactly one album,
  so tracks can be nested inside albums.
- **Artist → album is many-to-many.** A collab has several artists, a VA album
  has a different artist on each track, and an artist can appear on someone
  else's album. A tree would have to copy albums under several artists or pick
  one owner.

So albums hold their tracks, and artists live in a separate map keyed by ID.
Albums and tracks list the artist IDs they link to.

```
artists  <──many-to-many──  albums  ──one-to-many──>  tracks
   ^                                                     │
   └──────────────────many-to-many───────────────────────┘
```

```json
{
  "version": 2,
  "generated": 1766400000000,
  "artists": {
    "a7f3": { "name": "Anneke van Giersbergen", "mbid": "…" },
    "c19e": { "name": "Danny Cavanagh", "mbid": "…" }
  },
  "albums": {
    "b2d0": {
      "title": "In Parallel",
      "year": "2009",
      "credit": "Anneke van Giersbergen & Danny Cavanagh",
      "artists": ["a7f3", "c19e"],
      "compilation": false,
      "mbid": "…",
      "albumgain": -8.1,
      "folder": "Anneke/In Parallel",
      "modified": 1477837993913,
      "tracks": [
        {
          "id": "…", "disc": 1, "number": 1, "title": "…",
          "credit": "…", "artists": ["a7f3"],
          "file": "01 - Feel Alive.flac", "duration": 278000, "trackgain": -9.2,
          "type": "flac", "samplerate": 44100, "bits_per_sample": 16, "channels": 2, "bitrate": 900
        }
      ]
    }
  }
}
```

- A track's `credit` and `artists` are left out when they are the same as the
  album's. Every other field without a value is left out too, except an
  album's `folder`, which is `""` for files at the top of the library.
- `duration` is in whole milliseconds.
- Artists have no sort name: the scanner doesn't read sort tags, so the
  client keeps deriving it from the name.
- `folder` is the folder all of the album's files share; `file` is the path
  from there. An album split into `CD1/` and `CD2/` gets the parent folder and
  files such as `CD1/01 - Intro.flac`.
- The scanner writes tracks sorted by disc and number, so the client doesn't
  have to sort them.
- The audio fields (type, samplerate, bits, channels, bitrate) stay on each
  track.
- Cue tracks share a `file` and carry `start` and `end` in seconds, as now.
- The legacy fields MusicDBCore still accepts (`seconds`, `url`,
  `albumArtist`, `name`, `sortName`, `bio`) are not part of v2.

## Collabs, various-artist albums and keys

The display credit and the linked artists are kept apart. `credit` is the
string from the tag; `artists` holds the individual artists from
ARTISTS/ALBUMARTISTS or the MusicBrainz IDs. This follows the MusicBrainz
artist-credit model.

### Rules for the hard cases

| Case | Rule |
| --- | --- |
| Collab with ARTISTS tags | Link each artist. The album or track shows under each of them; the credit string still shows the full name. |
| Collab without ARTISTS tags | "A & B" stays one artist. No splitting on "&", "," or "feat.": that breaks names such as Simon & Garfunkel. |
| VA album with an album artist | Group by album artist as usual. |
| VA album without an album artist | Group by folder + album title, not by track artist, so the album doesn't split into one album per track artist. With one track artist, that artist is the album artist; with several, or with the compilation flag, link it to a reserved Various Artists entity. |
| Compilation flag set | Read TCMP (MP3), `cpil` (M4A) or COMPILATION (FLAC/Ogg) and set `compilation: true`. |
| Artist only on other people's albums | "Appears on" comes from the track → artist links. The client derives it; it isn't stored twice. |
| Track without an album tag | Goes into one album per folder, without a `title`. |

### Album and artist keys

| Entity | Key |
| --- | --- |
| Artist | Short hash of the casefolded name. When two artists with the same name have different MusicBrainz IDs in the tags, the ID is added to the hash for the second one. |
| Album | Short hash of the album artist key + title; folder + title when there is no album artist |

Keys come from names, not from MusicBrainz IDs. A lookup can find an ID
after the artist or album first appears; if the ID were part of the key, the
key would change at that moment. MusicBrainz IDs are stored as the `mbid`
field.

### Track IDs

v2 IDs are the first 16 hex characters of the SHA-1 of the same key string
v1 encodes: albumartist + album + disc + number + title + `_` + type. The
inputs stay the same; only the encoding changes.

1. **Shorter.** v1 IDs average 69 characters (measured on a 28,621-track
   copy of the collection). Hashing them cuts that file by 10% uncompressed
   and 12% gzipped; base64 barely compresses, so it weighs more after
   compression. In the smaller v2 file the share is larger, about 15%.
2. **Old IDs still work.** v1 IDs are base64, not a hash, so they decode back
   to the key string: `newId = sha1(base64decode(oldId))[0:16]`. JSMusicDB's
   `tracksByIds` converts an ID it doesn't find, so plugin data saved before
   the upgrade keeps working. Plugins can save the converted ID when they
   next write their data.
3. **Collisions are not a concern.** 16 hex characters are 64 bits. For
   32,543 tracks the chance that two share an ID is about 1 in 35 billion.
   The scanner still checks for duplicates and reports any it finds.
4. **Every track gets an ID.** When the tag-based formula has nothing to work
   with (no artist and no album artist), the ID comes from the relative path,
   plus `start` for a cue track. In format 1 such tracks have no ID, and MusicDBCore
   keeps only one of them.

A retag still changes the ID, as it does now.

**A MusicBrainz ID is not a usable track ID:**

- MusicBrainz IDs are random UUIDs that the MusicBrainz database hands out.
  They can't be calculated from a file, so every file without one would need
  a fallback ID, permanently and not just for a while. That means two kinds of
  ID, and a file's ID would change the moment Picard tags it.
- The tag Picard calls "MusicBrainz Track Id" is the *recording* ID. The same
  recording on an album and on a compilation has the same ID, so it isn't
  unique within a collection. Only "MusicBrainz Release Track Id" is unique
  per track.

The scanner can read the release track ID and store it as the track's `mbid`,
for scrobbling and lookups, without using it as the ID.

## Expected size

v2 should cut a track from about 694 to about 300 bytes, roughly 55% smaller.
For the maintainer's collection that is about 22.6 MB → 10 MB. Measured on
the README sample track:

| Change | Bytes per track | Saving |
| --- | --- | --- |
| Format 1 (`indent=2`) | 694 | |
| Compact JSON | 589 | 15% |
| Album fields moved to the album | 409 | 41% |
| Folder moved to the album, 16-character ID | ~300 (estimate) | ~55% |

node-mp3stream serves the file uncompressed; compression is left to a reverse
proxy. Where one compresses JSON, it shrinks the download several times more
than the format change does, because the repeated keys and names compress
well. The format change still pays off in parse time and memory in the client.

## Incremental scans

Parse only the folders that changed, and keep rewriting the whole output file.
Tag parsing is the expensive step, and over SMB each file's tags are read over
the network. Walking the tree and writing JSON are cheap at 32,543 tracks.

### State file

The scanner keeps `.scanner-state.json` in the destination folder, next to the
output. The output is a contract with consumers; the state is internal. Per
folder it records:

- each audio and `.cue` file with its size and mtime
- the tracks the folder produced, already split by cue sheets
- files that failed to parse, with their size and mtime, so a broken file
  isn't retried on every run
- `added`: when the scanner first saw the folder

The NAS scan and a desktop scan over SMB write to the same destination folder
and share this state. So the state uses paths relative to the scanned
directory, with `/`, and mtimes compared to the whole second (see below). A
lock file (`.scanner.lock`, holding the host and process ID) stops the two
from scanning at the same time; a lock older than a set time counts as stale
and is removed. Albums are
assembled from the tracks of all folders after each scan, so an album spread
over `CD1/` and `CD2/` stays whole when only one of them changed. Grouping
32,543 tracks takes milliseconds.

### Unit of work: the folder

If anything in a folder is added, removed, or has a different size or mtime,
the whole folder is rescanned.

- Cue resolution only looks inside one folder, so a changed `.cue` and the
  audio it claims are always rescanned together.
- It reuses the existing `--only` code: incremental mode works out the
  `--only` list automatically, and node-mp3stream's upload flow keeps working.

### Detecting changes

1. Walk the tree with `os.scandir` and stat every audio and cue file.
2. Compare each folder with the state. New folders are scanned, missing
   folders are dropped, changed folders are rescanned, and unchanged folders
   are copied from the state.
3. Build the output from the state and write it at once, as now.

A folder's mtime changes when files are added, removed or renamed. It does not
change when a file is retagged in place, which is what mutagen and Picard do.
A retag often keeps the file size too, because taggers write into existing
padding. So the file's mtime is the signal to trust.

Two things matter over SMB:

- **mtime precision differs.** The NAS's own disk stores nanoseconds, while
  SMB reports 100-nanosecond units, and some setups less. Because both sides
  share the state, comparing exact values would make every folder look
  changed each time the other side scans. Compare mtimes truncated to whole
  seconds, plus size.
- **A stat may be a network round trip.** On Linux, `DirEntry.stat()` makes a
  separate call; the cifs client often answers it from attributes cached by
  the directory listing, but that isn't guaranteed. On Windows, `scandir`
  returns the stat data for free. Measure the stat pass over SMB before
  deciding whether `--fast` should be the default there.

| Mode | Behaviour | Cost |
| --- | --- | --- |
| Default | Stat every audio and cue file | Trivial on the NAS; to be measured over SMB |
| `--fast` | Trust folder mtimes; misses in-place retags | Folder listings only |
| `--full` | Ignore the state, parse everything | Same as today |
| `--only <folder>` | Force a rescan of the named folders | As today |

### Album `modified`

In format 1 `modified` is the folder's mtime. Adding a cover image changes it, which
puts an old album back at the top of "latest additions". The state file's
`added` time can replace it: the first time the scanner saw the folder. On the
first v2 scan, `added` starts as the folder's mtime, so the order stays the
same.

## MusicBrainz IDs: owned by the scanner

The scanner is the only program that sets MusicBrainz IDs. art-downloader
reads the file and never writes it. That removes the race and the half-written
file: only the scanner writes the output, always through a temporary file and
a rename.

### Where an ID comes from

1. **Tags.** ARTISTS/ALBUMARTISTS IDs and "MusicBrainz Album Id", as the
   scanner reads them today. An ID from a tag always wins.
2. **Lookup, after every scan.** For an artist or album with no ID in its tags, the
   scanner searches MusicBrainz by name: the artist name, or the album artist
   plus album title. This is the lookup art-downloader used to do (until commit 61b160b), moved into
   the scanner, with MusicBrainz only. The Last.fm fallback is dropped, because
   it needs an API key.

### How lookups run

- **After the scan, as a separate pass.** The scan writes its output first,
  so new music shows up without waiting for the network. The lookup pass then
  writes the output again with the IDs it found.
- **Only for new keys.** Results are kept in the state file per artist and
  album key, with `source: "tag"` or `"lookup"`. A key that has been looked up
  isn't looked up again.
- **Misses are remembered.** A failed search is stored with the date, and
  retried only after 30 days, so a scan doesn't repeat thousands of failing
  searches.
- **Rate-limited.** One request a second, as MusicBrainz requires, with a
  `User-Agent` naming scanner.py, its version and its project URL. Retries
  follow `Retry-After`, as art-downloader does now.
- **Never fails the scan.** The output is already written when the pass
  starts. If MusicBrainz can't be reached, the pass stops, says so, and tries
  again at the next scan.

### Command line

| Option | Does |
| --- | --- |
| (none) | Scan, write the output, then look up missing IDs and write the output again |
| `--lookup-only` | No scan: look up missing IDs for the artists and albums in the state file, then write the output |
| `--no-lookup` | Scan only, no network requests: for offline use or a library fully tagged with Picard |

The first run is the slow one. At one request a second, 476 artists
and 2,431 albums take at most about 48 minutes, if nothing has an ID in its
tags; every ID from a tag saves a request. After that, only new artists and
albums are looked up, which takes seconds after a normal upload.

During that first run node-mp3stream reports the scan as running until the
lookup pass ends, and a scan asked for in the meantime waits for it. The
library itself is usable from the moment the scan's output is written. During the
pass the scanner writes `lookup:<percent>` to `progress.txt`, after the
scan's `100`. node-mp3stream turns that into its own status (see Lookup in
node-mp3stream and JSMusicDB), so clients never see the raw text.

### Lookup in node-mp3stream and JSMusicDB

A user can start a lookup without a scan from JSMusicDB's library
preferences.

**node-mp3stream**

- `POST /lookup` (operationId `startMusicBrainzLookup`) runs the scanner with
  `--lookup-only` and answers `202`, as `POST /rescan` does.
- It shares the scan queue: one scanner process at a time. A lookup asked for
  during a scan waits for it. A lookup asked for while the scan's own lookup
  pass is running, or with a lookup already waiting, isn't started again.
- `ScanProgress.status` gets a fourth value, `looking-up`, next to `ready`,
  `scanning` and `error`. `progress` is the percentage of that phase. A rescan
  reports `scanning`, then `looking-up`, then `ready`; a lookup on its own
  reports only `looking-up`. The `library.scan-progress` SSE event carries the
  same values.

**JSMusicDB**

- The collection preferences (`collection-preferences.ts`) get a second
  action under Rescan: "Look up MusicBrainz IDs", described as "Find missing
  MusicBrainz IDs for artists and albums".
- Both buttons are disabled while the server is scanning or looking up. The
  lookup button reads "Looking up…" while the status is `looking-up`, and the
  Rescan button shows that phase as part of a rescan.
- When the lookup ends, the scanner has rewritten the file, and the existing
  service-worker refresh reloads the collection.

A name search can pick the wrong artist when several share a name. Tags avoid
that, so the scan summary reports how many IDs came from tags, from lookups,
or are missing. That shows where tagging with Picard would help.

### Art without an ID

Albums without an ID get art from a name search in art-downloader (see
below), about 350 of the maintainer's 2,437 albums. art-downloader 1.14.2
does not do this: since commit 61b160b it skips every album without an ID, so
v2 has to add the search back.
Artists without an ID get no artist art from art-downloader, because the
artist art providers need an ID; JSMusicDB still looks for art in the browser.

## art-downloader: downloads art only

art-downloader reads `node-music.v2.json` and downloads missing art. It makes
no MusicBrainz ID lookups and writes nothing back into the file.

1. For each artist in `artists` with an `mbid`: download artist art if there
   is none yet (Fanart.tv, then Deezer).
2. For each album in `albums` with an `mbid`: download the cover if there is
   none yet (Cover Art Archive, then Deezer, then Last.fm by release ID).
3. Copy each album's cover to its `folder` as `cover.*`, if it has none. For
   an album split into `CD1/` and `CD2/`, that is the parent folder, so one
   cover serves both discs.
4. For each album without an `mbid`: search for a cover by album artist and
   title (Deezer, then Last.fm), as before commit 61b160b. The art file is named after the
   album key from the file, because there is no ID to name it after.
5. Skip, and report, artists without an ID.

Already done: the MusicBrainz and Last.fm ID lookups are gone (commit
61b160b) and art-downloader no longer writes the music file (commit
db3916a). What's left for v2 is reading the new format and adding back the
name search for albums without an ID. `output/albums.json`
stays, as the cache of the name search: album key → art URL, without IDs.
`LASTFMAPIKEY` is still needed for that search. `MUSIC_FILE` defaults to
`node-music.v2.json`.

## MusicDBCore for v2

The v2 file is already the shape MusicDBCore builds, so parsing becomes a
direct mapping instead of a rebuild.

- Remove `parseLine`, `parseTree`, `SourceTree` and `normalizeSource`, and the
  legacy `SourceJson` fields.
- Create one `Artist` per entry of `artists`, one `Album` per entry of
  `albums`, and its tracks in order. No lookups by escaped name to remove
  duplicates; keys come from the file.
- An album with several album artists is listed under each of them. `Album`
  gets `artists` and `credit` in place of the single `artist`; `isCollection`
  comes from `compilation` or from track artists that differ from the album's.
- Letters and years stay derived in the client: letters from the artist's
  sort name, years from albums.
- Tracks arrive sorted; artists and albums are still sorted with
  `Intl.Collator` in the client, as the order depends on locale.
- The filter for clients without FLAC support stays.
- Reject a file without `"version": 2` with a clear error, which JSMusicDB
  turns into "update node-mp3stream".

## Rollout

The scanner, server and client switch together. node-mp3stream pins the
scanner's version in its `package.json`, so its major version and the
scanner's major version move together.

| Package | Version | Change |
| --- | --- | --- |
| scanner.py | 3.0.0 | Writes `node-music.v2.json` and `.scanner-state.json`; stops writing `node-music.json`. Incremental scanning, lock file, MusicBrainz lookup after every scan and `--lookup-only`, compilation flag, an ID for every track. |
| node-mp3stream | 7.0.0 | Depends on scanner.py 3.x. `POST /lookup`, and the `looking-up` scan status (API spec change). Sends `max-age=0` for `/node-music.v2.json` (today that rule matches only `/node-music.json`, so v2 would get a one-year immutable cache). |
| MusicDBCore | 4.0.0 | Reads only v2 (see above). |
| JSMusicDB | next major | Fetches `/data/node-music.v2.json`. The service-worker refresh check looks for `node-music.v2.json` (`node-music.v2.json` doesn't contain the string `node-music.json`). On a 404, reads `/version` and tells the user to update node-mp3stream. "Look up MusicBrainz IDs" in the collection preferences. `tracksByIds` converts v1 track IDs. |
| art-downloader | next major | Reads v2: artists and albums from their maps, covers to the album's `folder`, art by ID and by name for albums without an ID (see art-downloader: downloads art only). |

A new file name makes mismatched versions fail loudly:

- An old JSMusicDB on a new server gets a 404 on `node-music.json` and shows
  "music data file not found". With the old name, it would load the v2 object
  as an empty collection without any error.
- A new JSMusicDB on an old server gets a 404 on `node-music.v2.json` and can
  say exactly what to update.

The first scan with 3.0.0 is a full scan, since there is no state file yet.

### Order of work

1. Done: scanner v2 output, an ID for every track, compilation flag. The
   scan reports how many artists and albums have an ID from tags, from
   lookups, or none.
2. Done: state file, lock file and incremental scans. Still to do: measure
   the stat pass over SMB on the real library.
3. Done: the lookup pass, `--lookup-only` and `--no-lookup`.
4. art-downloader on v2, downloading only.
5. MusicDBCore 4.0.0 on the v2 format.
6. The API spec, then node-mp3stream 7.0.0 and JSMusicDB, released together.
7. jsmusicdb-plugins: check the plugins against the new release.
8. Later: change feed, watch mode, parallel parsing.

## Later options

- **Change feed.** Write a `revision` number and a small `changes.json`
  (added, changed and removed album and track IDs) next to the snapshot.
  Clients then sync the difference instead of downloading the whole library
  again.
- **Watch mode.** inotify/watchdog feeds changed folders into the same
  pipeline. Works when the scanner runs on the NAS, not over SMB.
- **Parallel parsing.** `multiprocessing` for the files that do need parsing.
  Over SMB the gain depends on the network rather than the CPU.

## Plans per repository

| Repository | Plan |
| --- | --- |
| art-downloader | `fileformat-v2-plan.md` |
| MusicDBCore | `fileformat-v2-plan.md` |
| node-mp3stream-openapi-spec | `fileformat-v2-plan.md` |
| node-mp3stream | `fileformat-v2-plan.md` |
| JSMusicDB | `docs/fileformat-v2-plan.md` |
| jsmusicdb-plugins | `docs/fileformat-v2-plan.md` |

Writing those plans turned up details this plan didn't cover:

- **Paths.** A track's path on the server is now `folder + "/" + file`, or
  only `file` when `folder` is `""`. MusicDBCore puts it together, so
  `MediaSource.url`, `POST /api/media` and a plugin's `track.file` get the
  same path as in format 1.
- **Keys and routes.** JSMusicDB looks artists up as
  `mdb.artists[escapedName]` and albums as `mdb.albums["artist|album"]` in
  about 20 places, and its URLs are made of those names. MusicDBCore 4.0.0
  keeps those maps and their keys, so URLs and bookmarks keep working, and
  adds the file's keys (`Artist.key`, `Album.key`, `artistsByKey`,
  `albumsByKey`). Two artists whose sort names are the same, which v2 can
  now tell apart by MusicBrainz ID, get a suffix on the second one's
  `escapedName`.
- **Converting v1 IDs.** Two places in JSMusicDB find a track by an ID that
  someone saved: `tracksByIds` (playlist sources) and the plugin host's
  `library.track(id)`. Both are async, so they convert with
  `crypto.subtle`. MusicDBCore exports the conversion
  (`trackIdFromV1(id): Promise<string>`), and `getTrackById` stays
  synchronous.
- **A scan the lock blocks.** The scanner used to exit with 1 both when the
  scan failed and when another scan held the lock (a cron scan on the NAS,
  say). node-mp3stream couldn't tell those apart, and would report an error
  and drop the upload's `--only` scan. Done: the scanner now exits with 75
  (`EX_TEMPFAIL`) for a held lock, and node-mp3stream tries again a minute
  later. That ships in scanner 3.0.1.
- **Webhook receivers.** webhook-scrobbler sends the track `id`, so a
  receiver that saved v1 IDs sees new ones after the upgrade. The plugin's
  docs say how to convert them.

## Open questions

None at the moment.
