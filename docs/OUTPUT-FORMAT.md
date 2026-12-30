# Output format

[← README](../README.md)

- [Artist](#artist)
- [Album](#album)
- [Track](#track)
- [Artists of a credit](#artists-of-a-credit)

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

## Artist

| Field | Holds |
| --- | --- |
| `name` | The name as tagged, without spaces around it |
| `mbid` | MusicBrainz artist ID, from the tags or a lookup |

The key is a hash of the name, so it does not change when an ID is found.
Two artists of one name with different IDs in the tags get different keys.

## Album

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

## Track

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

## Artists of a credit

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
