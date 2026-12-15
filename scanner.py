#!/usr/bin/env python
# -*- coding: utf8 -*-
"""Scan a directory of music files and write their metadata as JSON."""

import argparse
import base64
import fnmatch
import json
import logging
import os
import sys
import time

from mutagen.flac import FLAC
from mutagen.mp4 import MP4
from mutagen.mp3 import MP3
from mutagen.oggvorbis import OggVorbis

import scanner.FlacTrack as FlacTrack
import scanner.Mp3Track as Mp3Track
import scanner.Mp4Track as Mp4Track
import scanner.OggTrack as OggTrack
from scanner._utils import Time
import scanner.cue as cue


PARSERS = (
    ("*.mp3", MP3, Mp3Track),
    ("*.flac", FLAC, FlacTrack),
    ("*.m4a", MP4, Mp4Track),
    ("*.ogg", OggVorbis, OggTrack),
)


def find_files(directory, pattern, onerror=None):
    for root, _folders, files in os.walk(directory, onerror=onerror):
        for basename in files:
            if fnmatch.fnmatch(basename.casefold(), pattern.casefold()):
                yield os.path.join(root, basename)


def parse_file(filename, parser, track_module, rootpath):
    song = parser(filename)
    if song is None:
        return None
    track = track_module.Track(song, filename, rootpath)
    return json.dumps(track.__dict__, sort_keys=True, indent=2)


def read_cue_sheets(rootpath, audio_files, report):
    """The cue sheets of the scan, by the audio file each one splits:
    path -> (sheet, FILE name, disc)."""
    claims = {}
    cue_files = sorted(find_files(rootpath, "*.cue"))
    by_folder = {}
    for path in cue_files:
        by_folder.setdefault(os.path.dirname(path), []).append(path)
    for path in cue_files:
        try:
            with open(path, "rb") as cue_file:
                sheet = cue.parse(cue.decode(cue_file.read()))
        except Exception as error:
            report(path, error)
            continue
        folder = os.path.dirname(path)
        siblings = by_folder[folder]
        disc = sheet.get("disc")
        if not disc and len(siblings) > 1:
            disc = siblings.index(path) + 1
        for cue_file in sheet["files"]:
            audio = cue.resolve_file(cue_file["name"], folder, audio_files)
            if audio and audio not in claims:
                claims[audio] = (sheet, cue_file["name"], disc)
    return claims


def _number(value):
    try:
        return int(str(value).split("/")[0])
    except (TypeError, ValueError):
        return None


def cue_records(record, sheet, file_name=None, disc=None):
    """The tracks a cue sheet makes of one audio file: one entry each, with
    `start` and `end` in seconds. The file is not a track of its own."""
    file_length = (record.get("duration") or 0) / 1000
    records = []
    for name, track, start, end in cue.segments(sheet):
        if file_name is not None and name != file_name:
            continue
        entry = dict(record)
        hidden = track.get("hidden", False)
        entry["title"] = track.get("title") or (cue.HIDDEN_TRACK_TITLE if hidden else record.get("title"))
        entry["artist"] = track.get("performer") or sheet.get("performer") or record.get("artist")
        entry["albumartist"] = sheet.get("performer") or record.get("albumartist")
        entry["album"] = sheet.get("title") or record.get("album")
        entry["year"] = sheet.get("date") or record.get("year")
        entry["number"] = track["number"]
        entry["disc"] = _number(disc or sheet.get("disc")) or record.get("disc") or 1
        if track.get("trackgain") is not None:
            entry["trackgain"] = track["trackgain"]
        if sheet.get("albumgain") is not None:
            entry["albumgain"] = sheet["albumgain"]
        stop = end if end is not None else file_length
        entry["duration"] = max(0, stop - start) * 1000
        if start or end is not None:
            entry["start"] = start
            entry["end"] = stop
        idartist = entry["albumartist"] or entry["artist"] or ""
        entry["id"] = base64.b64encode(
            bytes(
                idartist + (entry["album"] or "") + str(entry["disc"]) + str(entry["number"]) + (entry["title"] or "") + "_" + str(record.get("type")),
                "utf-8",
            )
        ).decode()
        records.append(json.dumps(entry, sort_keys=True, indent=2))
    return records


def expand(record, claim):
    """A scanned file as tracks: split by a cue sheet, or as it is."""
    if claim is None and '"cuesheet"' not in record:
        return [record]
    data = json.loads(record)
    embedded = data.pop("cuesheet", None)
    if claim is not None:
        sheet, file_name, disc = claim
        return cue_records(data, sheet, file_name, disc) or [json.dumps(data, sort_keys=True, indent=2)]
    sheet = cue.parse(embedded)
    return cue_records(data, sheet) or [json.dumps(data, sort_keys=True, indent=2)]


def report_error(path, error, logger):
    error_type = type(error).__name__
    print(
        "Error scanning '{}': {}: {}".format(path, error_type, error),
        file=sys.stderr,
    )
    logger.error(
        "Error scanning '%s': %s: %s",
        path,
        error_type,
        error,
        exc_info=(
            (type(error), error, error.__traceback__)
            if error.__traceback__
            else None
        ),
    )


def update_info(progress_file, scanned, countfiles, start, show_info):
    percent = int(scanned / countfiles * 100) if countfiles else 100
    progress_file.seek(0)
    progress_file.write(str(percent))
    progress_file.truncate()
    if countfiles > 100 and scanned % max(1, countfiles // 100) == 0 and show_info:
        elapsed = time.time() - start
        eta = (elapsed / percent) * 100 - elapsed if percent else 0
        sys.stdout.write(
            "{}% done, ETA: {}\r".format(percent, Time.ums(eta, False))
        )
        sys.stdout.flush()


def scan(rootpath, destpath, show_info=False, logger=None):
    logger = logger or logging.getLogger(__name__)
    os.makedirs(destpath, exist_ok=True)

    start = time.time()
    files_by_type = [
        (filename, parser, track_module)
        for pattern, parser, track_module in PARSERS
        for filename in find_files(
            rootpath,
            pattern,
            onerror=lambda error: report_error(
                error.filename or rootpath, error, logger
            ),
        )
    ]
    claims = read_cue_sheets(
        rootpath,
        [filename for filename, _parser, _module in files_by_type],
        lambda path, error: report_error(path, error, logger),
    )
    countfiles = len(files_by_type)
    print(
        "Found {0} media files in {1}".format(
            countfiles, Time.ums(time.time() - start, False)
        )
    )
    print(
        "Starting scan for {0} media files in '{1}'".format(
            countfiles, rootpath
        )
    )

    json_records = []
    with open(
        os.path.join(destpath, "progress.txt"), "w", encoding="utf-8"
    ) as progress_file:
        update_info(progress_file, 0, countfiles, start, show_info)
        for scanned, (filename, parser, track_module) in enumerate(
            files_by_type, start=1
        ):
            try:
                record = parse_file(filename, parser, track_module, rootpath)
                if record is not None:
                    json_records.extend(expand(record, claims.get(filename)))
            except Exception as error:
                report_error(filename, error, logger)
            finally:
                update_info(
                    progress_file, scanned, countfiles, start, show_info
                )

        with open(
            os.path.join(destpath, "node-music.json"),
            "w",
            encoding="utf-8",
        ) as json_file:
            json_file.write("[" + ",\n".join(json_records) + "]")

    end = time.time()
    print("Done scanning, time taken: {0}".format(Time.ums(end - start, False)))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Scans a directory for music files and writes the output JSON "
            "to an optional destination directory"
        )
    )
    parser.add_argument("scanpath", metavar="scanpath", help="directory to scan")
    parser.add_argument(
        "--destpath",
        metavar="destination path",
        help="directory to place the output JSON in",
    )
    parser.add_argument(
        "--stdout",
        metavar="stdout",
        help="print scan progress to stdout or not",
    )
    args = parser.parse_args(argv)

    rootpath = os.path.abspath(args.scanpath)
    if not os.path.isdir(rootpath):
        parser.error("scanpath is not a directory: {}".format(args.scanpath))
    destpath = os.path.abspath(args.destpath or args.scanpath)
    logging.basicConfig(filename="scanner.log", level=logging.DEBUG)
    scan(rootpath, destpath, show_info=args.stdout == "True")
    return 0


if __name__ == "__main__":
    sys.exit(main())
