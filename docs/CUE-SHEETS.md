# Cue sheets

[← README](../README.md)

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
