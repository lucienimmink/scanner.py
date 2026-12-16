# scanner.py

A music library scanner written in Python 3. It reads MP3, FLAC, M4A, and Ogg
Vorbis files.
The output is a JSON file which can be used to display the collection. One of the possible programs that can use this JSON is [JSMusicDB](https://github.com/lucienimmink/JSMusicDB)
The aim of this program is to be as fast as possible.

To scan only some folders, for example after files were added to one album,
name them with `--only`, relative to the scanned directory; give it once per
folder. The entries of the last scan outside those folders are kept, and a
folder that no longer exists loses its entries. Without an earlier
`node-music.json` it scans everything.

```sh
python scanner.py /music --destpath /data --only "Opeth/Deliverance"
```

The script performs a single scan and exits. It writes `node-music.json` (at
once, so a reader never sees half of it) and
`progress.txt` to the destination directory (the scanned directory by default).
When an audio file cannot be read, the scanner reports its path, the exception
type, and the error message, then continues with the remaining files. Details
are also written to `scanner.log` in the current working directory.

Run the focused scanner tests with `python -m unittest discover`.

## Output format

The output JSON is 1 array with objects holding the track info

## Track node

```javascript
{
  "album": "Adrenaline Mob",
  "albumartist": null,
  "albumgain": -9.9,
  "artist": "Adrenaline Mob",
  "disc": null,
  "duration": 278000,
  "id": "QWRyZW5hbGluZSBNb2JBZHJlbmFsaW5lIE1vYjFQc3ljaG9zYW5l",
  "modified": 1477837993913.5518,
  "number": 1,
  "path": "Adrenaline Mob/Adrenaline Mob - Adrenaline Mob EP/Adrenaline Mob - Adrenaline Mob EP - 01 - Psychosane.mp3",
  "title": "Psychosane",
  "trackgain": -12.3,
  "year": "2011",
  "type": "mp3",
  "samplerate": 44100,
  "bitrate": 320,
  "bits_per_sample": 16,
  "channels": 2,
  "artists": ["Adrenaline Mob"],
  "albumartists": [],
  "artistmbids": [],
  "albumartistmbids": [],
  "artistmbid": null,
  "albummbid": null
}
```

The album artist of FLAC and Ogg files is read from `ALBUMARTIST` or
`ALBUM ARTIST`: foobar2000 writes the second, and reads both.

## Artists and MusicBrainz IDs

`artist` and `albumartist` hold the display name from the tags, such as
"Anneke van Giersbergen & Danny Cavanagh". When a tagger such as MusicBrainz
Picard has written each credited artist on its own, the scanner also reads:

| Field | From the tag | Holds |
| --- | --- | --- |
| `artists` | ARTISTS | every track artist, in order |
| `albumartists` | ALBUMARTISTS | every album artist, in order |
| `artistmbids` | MusicBrainz Artist Id | the MusicBrainz ID of each track artist |
| `albumartistmbids` | MusicBrainz Album Artist Id | the MusicBrainz ID of each album artist |
| `artistmbid` | | the ID of the album artist (or the track artist without one), only when there is one ID: a collaboration has no single artist to look up |
| `albummbid` | MusicBrainz Album Id | the MusicBrainz release ID |

Without those tags, `artists` and `albumartists` hold the plain tag (an empty
list when it is missing) and the IDs are empty.

## Cue sheets

A `.cue` file, or a cue sheet embedded in a FLAC file (`CUESHEET`), splits
an audio file into tracks. Each track is its own node, with the path of the
audio file and `start` and `end`, in seconds: the part of the file it plays.
The audio file itself is not a track. A player that does not know `start`
and `end` plays the whole file.

```javascript
{
  "album": "Blackwater Park",
  "albumartist": "Opeth",
  "number": 2,
  "title": "Bleak",
  "path": "Opeth - Blackwater Park/Opeth - Blackwater Park.flac",
  "start": 623,
  "end": 1179.4933333333333,
  "duration": 556493.3333333333,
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
