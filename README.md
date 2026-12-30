# scanner.py

A music library scanner written in Python 3. It reads MP3, FLAC, M4A, and Ogg
Vorbis files and writes the collection as one JSON file, which
[JSMusicDB](https://github.com/lucienimmink/JSMusicDB) shows through
node-mp3stream. The aim of this program is to be as fast as possible.

It needs Python 3.10 or later, and no other packages: Mutagen, which reads the
tags, is included.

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
| `node-music.v2.json` | The collection, in [format 2](docs/OUTPUT-FORMAT.md) |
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

## Contents

- [Options](#options)
- [Tests](#tests)
- [Documentation](#documentation)
- [Credits](#credits)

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

## Tests

```sh
python -m unittest discover
```

## Documentation

| Document                                       | What it covers                                                 |
| ---------------------------------------------- | -------------------------------------------------------------- |
| [Output format](docs/OUTPUT-FORMAT.md)         | Format 2: albums, tracks and artists, and how they are grouped |
| [MusicBrainz IDs](docs/MUSICBRAINZ-IDS.md)     | Where missing IDs come from, and how the lookup goes           |
| [Incremental scans](docs/INCREMENTAL-SCANS.md) | What is parsed again, and what happens when a scan stops       |
| [Cue sheets](docs/CUE-SHEETS.md)               | How one file becomes several tracks                            |

## Credits

- [Mutagen](https://github.com/quodlibet/mutagen), by Michael Urman, Joe
  Wreschnig, Christoph Reiter and others, reads the tags and audio
  properties. Version 1.48.1 is included in `mutagen/`, under the GPL,
  version 2 or later.
- [MusicBrainz](https://musicbrainz.org/) and
  [ListenBrainz](https://listenbrainz.org/), by the
  [MetaBrainz Foundation](https://metabrainz.org/), and
  [Last.fm](https://www.last.fm/) provide the MusicBrainz IDs that the tags
  don't have.
