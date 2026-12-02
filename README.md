# scanner.py

A music library scanner written in Python 3. It reads MP3, FLAC, M4A, and Ogg
Vorbis files.
The output is a JSON file which can be used to display the collection. One of the possible programs that can use this JSON is [JSMusicDB](https://github.com/lucienimmink/JSMusicDB)
The aim of this program is to be as fast as possible; so no incremental updates are available.

The script performs a single scan and exits. It writes `node-music.json` and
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
  "channels": 2
}
```
