# -*- coding: utf8 -*-
"""Cue sheets: the rules JSMusicDB uses for dropped files, so a cue sheet
gives the same tracks in the collection as when it is dropped.

- A `.cue` file is UTF-8 when it decodes as it, else Windows-1252, as CD
  rippers on Windows write them. A byte order mark is ignored.
- A track runs from its INDEX 01 to the next track's INDEX 01 in the same
  file, so the gap before a track stays with the track before it.
- Audio before track 1 that is longer than two seconds is track 0, the
  hidden track.
- A FILE is found by its name, else by the same name with another audio
  extension (a `.wav` rip converted to `.flac`), else as the only audio file
  in the cue sheet's folder.
"""

import os
import re

FRAMES = 75
HIDDEN_TRACK_MIN = 2
HIDDEN_TRACK_TITLE = "Hidden track"
AUDIO_EXTENSIONS = (".mp3", ".flac", ".m4a", ".ogg")


def decode(data):
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def cue_time(text):
    parts = text.split(":")
    if len(parts) != 3:
        return None
    try:
        minutes, seconds, frames = (int(part) for part in parts)
    except ValueError:
        return None
    return minutes * 60 + seconds + frames / FRAMES


def _words(line):
    return [quoted if quoted else plain for quoted, plain in re.findall(r'"([^"]*)"|(\S+)', line)]


def _gain(text):
    match = re.match(r"\s*(-?[0-9.]+)", text or "")
    return float(match.group(1)) if match else None


def parse(text):
    """The album, and each file with its audio tracks."""
    sheet = {"files": []}
    current_file = None
    track = None
    for raw in re.split(r"\r\n|\n|\r", text):
        words = _words(raw.strip())
        if not words:
            continue
        command = words[0].upper()
        rest = words[1:]
        value = rest[0] if rest else ""
        if command == "REM" and rest:
            key = rest[0].upper()
            remark = " ".join(rest[1:])
            target = track if track is not None else sheet
            if key == "GENRE":
                sheet["genre"] = remark
            elif key == "DATE":
                sheet["date"] = remark
            elif key == "DISCNUMBER":
                sheet["disc"] = remark
            elif key == "REPLAYGAIN_ALBUM_GAIN":
                sheet["albumgain"] = _gain(remark)
            elif key == "REPLAYGAIN_TRACK_GAIN" and track is not None:
                target["trackgain"] = _gain(remark)
            elif key == "MUSICBRAINZ_ALBUMID":
                sheet["mbid"] = remark
        elif command == "FILE":
            current_file = {"name": value.replace("\\", "/"), "tracks": []}
            sheet["files"].append(current_file)
            track = None
        elif command == "TRACK":
            if current_file is None or len(rest) < 2 or rest[1].upper() != "AUDIO":
                # data tracks are not played
                track = None
                continue
            try:
                number = int(value)
            except ValueError:
                track = None
                continue
            track = {"number": number}
            current_file["tracks"].append(track)
        elif command in ("TITLE", "PERFORMER", "SONGWRITER"):
            key = command.lower()
            if track is not None:
                track[key] = value
            elif current_file is None or not current_file["tracks"]:
                sheet[key] = value
        elif command == "INDEX" and track is not None and len(rest) >= 2:
            time = cue_time(rest[1])
            if time is None:
                continue
            if rest[0] == "01":
                track["start"] = time
            elif rest[0] == "00":
                track["pregap"] = time
    return sheet


def segments(sheet):
    """The part of its file each track plays: (file name, track, start, end)."""
    result = []
    for cue_file in sheet["files"]:
        tracks = [track for track in cue_file["tracks"] if "start" in track]
        for index, track in enumerate(tracks):
            if index == 0 and track["number"] != 0 and track["start"] > HIDDEN_TRACK_MIN:
                result.append(
                    (cue_file["name"], {"number": 0, "title": HIDDEN_TRACK_TITLE, "hidden": True}, 0, track["start"])
                )
            following = tracks[index + 1] if index + 1 < len(tracks) else None
            result.append((cue_file["name"], track, track["start"], following["start"] if following else None))
    return result


def resolve_file(name, cue_folder, audio_files):
    """The audio file a FILE line names, among the audio files of the scan."""
    wanted = os.path.normcase(os.path.normpath(os.path.join(cue_folder, name)))
    by_path = {os.path.normcase(os.path.normpath(path)): path for path in audio_files}
    if wanted in by_path:
        return by_path[wanted]
    stem = os.path.splitext(wanted)[0]
    for extension in AUDIO_EXTENSIONS:
        if stem + extension in by_path:
            return by_path[stem + extension]
    in_folder = [
        path
        for path in audio_files
        if os.path.normcase(os.path.dirname(os.path.normpath(path))) == os.path.normcase(os.path.normpath(cue_folder))
    ]
    return in_folder[0] if len(in_folder) == 1 else None
