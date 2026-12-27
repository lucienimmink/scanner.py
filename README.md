# scanner.py

A music library scanner written in Python 3. It reads MP3, FLAC, M4A, and Ogg
Vorbis files and writes the collection as one JSON file, which
[JSMusicDB](https://github.com/lucienimmink/JSMusicDB) shows through
node-mp3stream. The aim of this program is to be as fast as possible.

```sh
python scanner.py /music --destpath /data
```

or, with npm (options go after `--`):

```sh
npm run scan -- /music --destpath /data
```

A run scans once and exits. It writes these files to the destination
directory (the scanned directory by default):

| File | Holds |
| --- | --- |
| `node-music.v2.json` | The collection, in format 2 (below) |
| `.scanner-state.json` | What the last scan found, so the next one parses only what changed |
| `progress.txt` | Progress of a running scan: a percentage, `lookup:<percent>` while MusicBrainz IDs are looked up, `100` when done |
| `.scanner.lock` | Present while a scan runs |

The collection and the state are written at once, so a reader never sees
half a file. When an audio file cannot be read, the scanner reports its
path, the exception type and the error message, then continues with the
remaining files. Details are also written to `scanner.log` in the current
working directory. After the scan it prints how many artists and albums have
a MusicBrainz ID, from tags or from lookups.

Version 3 writes only format 2. It no longer writes `node-music.json`; a
node-mp3stream that reads that file needs its next major version.

## Options

| Option | Does |
| --- | --- |
| (none) | Scan what changed, write the collection, then look up missing MusicBrainz IDs and write it again |
| `--only <folder>` | Scan only this folder, relative to the scanned directory, and keep the rest of the last scan; give it once per folder. A folder that no longer exists loses its tracks. Without an earlier scan it scans everything. |
| `--full` | Parse every file again. When each album was first seen and the MusicBrainz IDs found by lookup are kept. |
| `--fast` | Check folder times instead of each file. Faster over a network share, but misses tags edited in place: editing tags changes a file's time, not its folder's. |
| `--no-lookup` | Look up no MusicBrainz IDs, so make no network requests |
| `--lookup-only` | Do not scan: only look up missing MusicBrainz IDs for the last scan |
| `--canonical <folder>` | Look up IDs in the MetaBrainz canonical data in this folder, without network. Default: `secure/musicbrainz-canonical` in the destination |
| `--skip <service>` | Do not ask this web service to look up IDs: `listenbrainz`, `musicbrainz` or `lastfm`; give it once per service. With all three, only the canonical data is asked. |
| `--stdout True` | Print progress |
| `--debug` | Log every step to stdout, with times: why each folder is parsed, each file and how long it took, each lookup request and answer, and how long writing took. These lines never go to `scanner.log`, which keeps only errors and warnings. |

```sh
python scanner.py /music --destpath /data --only "Opeth/Deliverance"
```

Run the tests with `python -m unittest discover`.

## Incremental scans

A scan stats every audio and cue file and compares its size and time with
the last scan. A folder with a file added, removed or changed is parsed
again as a whole (a cue sheet only finds files in its own folder); every
other folder keeps its tracks from the state file. A file's time is compared
in whole seconds, so a scan on a NAS and one from another machine over SMB
can share one destination: SMB reports times less precisely. While parsing, the
state is saved at least once a minute, and when the scan is stopped (Ctrl+C,
an error), so the next scan parses only the folders that were not done yet.
The collection itself is written when parsing is complete. Two scans of
one destination never run at once: the second stops with an error and
exit code 75 (`EX_TEMPFAIL`), so a caller can try again later. A lock
left behind by a scan that died is removed when its process is gone, or
after 24 hours.

## MusicBrainz IDs

The IDs of artists and albums come from the tags (as MusicBrainz Picard
writes them). For an artist or album without one, the scanner looks it up by name after
the scan: the artist name, or the album title with its album artist. Only an
exact match counts, as a guess can name the wrong artist.

With the [MetaBrainz canonical data](https://musicbrainz.org/doc/Canonical_MusicBrainz_data)
in the canonical folder (`secure/musicbrainz-canonical` in the destination,
or `--canonical`), the scanner looks there first, on disk: no request goes
out for what it has. Download a dump from
[data.metabrainz.org](https://data.metabrainz.org/pub/musicbrainz/canonical_data/)
and extract it there (`tar --zstd -xf musicbrainz-canonical-dump-….tar.zst`):
the scanner finds `canonical_musicbrainz_data.csv` in the folder or below
it, the newest when there are several. The first lookup after a new dump
reads it whole and writes an index of it next to it,
`canonical-index.sqlite`: that takes a few minutes on a NAS, and later
lookups take a moment. Without Python's `sqlite3`, or when the index cannot
be written, each lookup reads the file whole. An artist name must belong to
one artist only; an album takes the release that most of its recordings
name, and a compilation is matched by the artists of its tracks. A name
that was not found is looked up again once the file is newer.

What the canonical data does not have, or all of it without the canonical
data, goes to web services, asked in turn until one finds the ID:

| Service | Used | Matches |
| --- | --- | --- |
| [ListenBrainz](https://listenbrainz.org/) MBID mapper | with `LISTENBRAINZ_TOKEN`, a user token from [your settings](https://listenbrainz.org/settings/) | A track of the artist or album, with its album: the artist credit and album title it answers must be the ones asked for. It keeps answering while MusicBrainz sheds search load. |
| MusicBrainz search | always | The artist name, or the album title with its artist credit |
| [Last.fm](https://www.last.fm/api) | with `LASTFM_API_KEY` | The artist name, or the album title with its artist. Its IDs are at times out of date, so it comes last. |

`--skip` leaves a service out, for instance while it is slow. A name it
was not asked about is asked again once it is no longer skipped.

Each sends one request a second (Last.fm two). When one is busy (HTTP 429
or 5xx; MusicBrainz also answers 503 to everyone while it sheds search
load), the scanner waits longer between tries and between requests. After
about two minutes without an answer, without network, or when it refuses the
token or key, that service is left out until the next scan, and the others
go on; the lookup stops when none is left. The collection is written either
way.

Each answer is kept in the state file, with the source of a found ID and
the sources asked for a name that was not found: a found ID is not looked up
again, and a name that was not found is looked up again after 30 days, once
the canonical data is newer, or as soon as a source is there that was not
asked (a token or key set since, or the web services after the canonical
data). A name is only kept as not found when every source answered: one
left out is asked again at the next scan.

While the lookup runs, `progress.txt` holds `lookup:<percent>` of its
current step, and `lookup-progress.json` what it does, for a server to show
(written at most once a second, and removed when the lookup ends):

| Field | Holds |
| --- | --- |
| `step` | `indexing`: writing the index of the canonical data; `reading`: reading the canonical data whole, without an index; `searching`: asking the sources about each artist and album |
| `source` | The source asked now: `canonical data`, `ListenBrainz`, `MusicBrainz` or `Last.fm` |
| `done`, `total` | Artists and albums looked up, and to look up |
| `found` | IDs found so far |
| `current` | The artist, or `artist – album`, looked up now |
| `unavailable` | Web services left out until the next scan |

## Output format

Format 2 has the albums, each with its tracks, and the artists, which albums
and tracks point to by key: an album can have several artists, and an artist
can be on albums of others. Fields without a value are left out.

```javascript
{
  "version": 2,
  "generated": 1766400000000, // when the scan ran, in ms
  "artists": {
    "a7f3c1d2e4b5a6c7": { "name": "Anneke van Giersbergen", "mbid": "…" },
    "c19e0b2a3d4f5e6a": { "name": "Danny Cavanagh" }
  },
  "albums": {
    "b2d07e1f3a5c9d8b": {
      "title": "In Parallel",
      "year": "2009",
      "credit": "Anneke van Giersbergen & Danny Cavanagh",
      "artists": ["a7f3c1d2e4b5a6c7", "c19e0b2a3d4f5e6a"],
      "compilation": false,
      "mbid": "…",
      "albumgain": -8.1,
      "folder": "Anneke/In Parallel",
      "modified": 1477837993000,
      "tracks": [
        {
          "id": "5e9b3c9caec5e269",
          "disc": 1,
          "number": 1,
          "title": "Feel Alive",
          "file": "01 - Feel Alive.flac",
          "duration": 278000,
          "trackgain": -9.2,
          "type": "flac",
          "samplerate": 44100,
          "bits_per_sample": 16,
          "channels": 2,
          "bitrate": 900
        }
      ]
    }
  }
}
```

### Artist

| Field | Holds |
| --- | --- |
| `name` | The name as tagged, without spaces around it |
| `mbid` | MusicBrainz artist ID, from the tags or a lookup |

The key is a hash of the name, so it does not change when an ID is found.
Two artists of one name with different IDs in the tags get different keys.

### Album

| Field | Holds |
| --- | --- |
| `title` | Album title; left out for tracks without an album tag, which make one album per folder |
| `year` | As tagged |
| `credit` | The album artist as displayed, such as "A & B"; "Various Artists" for a compilation |
| `artists` | Keys of the album artists |
| `compilation` | Whether the album is a compilation |
| `mbid` | MusicBrainz release ID, from the tags or a lookup |
| `albumgain` | ReplayGain album gain in dB |
| `folder` | The folder all its files share, relative to the scanned directory, with `/` |
| `modified` | When the scanner first saw its newest folder, in ms. The first scan with version 3 uses the folder's time. |
| `tracks` | Its tracks, by disc and number |

An album is grouped by album artist and title. Spaces around a name or an album
title don't count: " Opeth" and "Opeth" are one artist. Without an album artist tag,
the tracks of one folder and title are one album: with one track artist,
that artist is the album artist; with several, or with the compilation flag
(TCMP, `cpil` or COMPILATION), the album is by Various Artists. A disc folder
such as `CD1` or `Disc 2` counts as the folder it is in.

Two albums of one name, such as an original and its remix, are an album each
when they are in different folders and have different MusicBrainz Album Ids in
their tags. Without an ID in one of them or in both, their years tell them
apart, when each folder has one year and they have a track with the same disc
and track number: the discs of one album have not. The oldest one keeps the key
and track IDs that it had alone; a folder that neither tells apart belongs to
the one of its year, or else to the oldest. An album that only its year tells
apart is not looked up, as its name also finds the other one.

### Track

| Field | Holds |
| --- | --- |
| `id` | Unique ID (below) |
| `disc`, `number`, `title` | As tagged |
| `credit` | The track artist as displayed; left out when it is the album's credit |
| `artists` | Keys of the track artists; left out when they are the album's |
| `file` | Path from the album's `folder` |
| `start`, `end` | The part of the file the track is, in seconds: a cue sheet track |
| `duration` | Length in whole ms |
| `trackgain` | ReplayGain track gain in dB |
| `type`, `samplerate`, `bits_per_sample`, `channels`, `bitrate` | Audio properties |
| `mbid` | MusicBrainz release track ID: unique per track of a release, unlike the "MusicBrainz Track Id" tag, which is the recording |

The ID is 16 hex characters of the SHA-1 of the album artist (else the
artist), album, disc, number, title and type, the text that format 1 encoded
in base64. A format 1 ID therefore converts to its format 2 ID as
`sha1(base64decode(id))[0:16]`. A track without artist or album gets an ID
from its path instead. A track of another edition of an album whose ID an
older edition has too gets the SHA-1 of that ID with the MusicBrainz Album Id or the year, so the two differ.

### Artists of a credit

`credit` holds the display name from the tags, such as "Anneke van
Giersbergen & Danny Cavanagh". When a tagger such as MusicBrainz Picard has
written each credited artist on its own, `artists` points to each of them:

| Tag | Gives |
| --- | --- |
| ARTISTS | the track artists, in order |
| ALBUMARTISTS | the album artists, in order |
| MusicBrainz Artist Id | the ID of each track artist |
| MusicBrainz Album Artist Id | the ID of each album artist |
| MusicBrainz Album Id | the album's `mbid` |
| MusicBrainz Release Track Id | the track's `mbid` |

Without those tags, the credit is one artist: "A & B" is never split, as
that would break names such as Simon & Garfunkel.

The album artist of FLAC and Ogg files is read from `ALBUMARTIST` or
`ALBUM ARTIST`: foobar2000 writes the second, and reads both.

## Cue sheets

A `.cue` file, or a cue sheet embedded in a FLAC file (`CUESHEET`), splits
an audio file into tracks. Each track is its own entry, with the audio file
as `file` and `start` and `end`, in seconds: the part of the file it plays.
The audio file itself is not a track. A player that does not know `start`
and `end` plays the whole file.

```javascript
{
  "number": 2,
  "title": "Bleak",
  "file": "Opeth - Blackwater Park.flac",
  "start": 623,
  "end": 1179.4933333333333,
  "duration": 556493,
  ...
}
```

The rules are the ones JSMusicDB uses for dropped cue sheets:

- A `.cue` file is UTF-8 when it decodes as it, otherwise Windows-1252.
- A track runs from its `INDEX 01` to the next track's `INDEX 01`.
- Audio before track 1 that is longer than two seconds is track 0, the
  hidden track.
- A `FILE` is found by its name, else by the same name with another audio
  extension, else as the only audio file in the cue sheet's folder.
- With several cue sheets in one folder and no `REM DISCNUMBER`, each is a
  disc, in name order.
