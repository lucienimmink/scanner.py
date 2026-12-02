#!/usr/bin/env python
# -*- coding: utf8 -*-
"""Scan a directory of music files and write their metadata as JSON."""

import argparse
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
                    json_records.append(record)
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
