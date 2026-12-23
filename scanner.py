#!/usr/bin/env python
# -*- coding: utf8 -*-
"""Scan a directory of music files and write the collection as JSON.

The collection is written in format 2 (see fileformat-plan.md). A scan
parses only the folders that changed since the last one, as the state file
records them; then it looks up MusicBrainz IDs that the tags do not give.
"""

import argparse
import fnmatch
import json
import logging
import math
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
from scanner._utils import Time, duration_text, short_hash, time_left, track_id
import scanner.cue as cue
import scanner.library as library
import scanner.lookup as lookup
import scanner.state as state_store

OUTPUT_FILE = "node-music.v2.json"
# where the MetaBrainz canonical data dump is looked for, in destpath
DEFAULT_CANONICAL = ("secure", "musicbrainz-canonical")
# step by step messages; shown with --debug
log = logging.getLogger("scanner")
# while parsing, the state is saved at least this often, in seconds, so a
# stopped scan resumes where it was
SAVE_INTERVAL = 60

PARSERS = (
    ("*.mp3", MP3, Mp3Track),
    ("*.flac", FLAC, FlacTrack),
    ("*.m4a", MP4, Mp4Track),
    ("*.ogg", OggVorbis, OggTrack),
)
AUDIO_EXTENSIONS = tuple(pattern[1:] for pattern, _parser, _module in PARSERS)
CUE_EXTENSION = ".cue"


def version():
    """The scanner's version, from package.json."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "package.json"), encoding="utf-8") as package:
            return json.load(package).get("version", "unknown")
    except (OSError, ValueError):
        return "unknown"


def parser_for(filename):
    for pattern, parser, track_module in PARSERS:
        if fnmatch.fnmatch(filename.casefold(), pattern):
            return parser, track_module
    return None


def parse_file(filename, parser, track_module, rootpath):
    """The tags of one audio file, as a track record; None when mutagen
    does not know the file."""
    song = parser(filename)
    if song is None:
        return None
    track = track_module.Track(song, filename, rootpath)
    return dict(track.__dict__)


def read_cue_sheets(cue_files, audio_files, report):
    """The cue sheets of one folder, by the audio file each one splits:
    path -> (sheet, FILE name, disc)."""
    claims = {}
    cue_files = sorted(cue_files)
    for path in cue_files:
        try:
            with open(path, "rb") as cue_file:
                sheet = cue.parse(cue.decode(cue_file.read()))
        except Exception as error:
            report(path, error)
            continue
        folder = os.path.dirname(path)
        disc = sheet.get("disc")
        if not disc and len(cue_files) > 1:
            disc = cue_files.index(path) + 1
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
        # the file's artist lists and IDs belong to the file's tags, not to
        # names the cue sheet gives instead
        if entry["artist"] != record.get("artist"):
            entry["artists"], entry["artistmbids"] = [entry["artist"]], []
        if entry["albumartist"] != record.get("albumartist"):
            entry["albumartists"], entry["albumartistmbids"] = [entry["albumartist"]], []
        entry["album"] = sheet.get("title") or record.get("album")
        entry["year"] = sheet.get("date") or record.get("year")
        entry["number"] = track["number"]
        entry["disc"] = _number(disc or sheet.get("disc")) or record.get("disc") or 1
        entry.pop("trackmbid", None)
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
        entry["id"] = track_id(
            idartist + (entry["album"] or "") + str(entry["disc"]) + str(entry["number"]) + (entry["title"] or "") + "_" + str(record.get("type"))
        )
        records.append(entry)
    return records


def expand(record, claim):
    """A scanned file as tracks: split by a cue sheet, or as it is."""
    embedded = record.pop("cuesheet", None)
    if claim is not None:
        sheet, file_name, disc = claim
        return cue_records(record, sheet, file_name, disc) or [record]
    if embedded is not None:
        return cue_records(record, cue.parse(embedded)) or [record]
    return [record]


def with_id(record):
    """Every track has an ID: without artist or album the tags give none,
    so it comes from the path, and the start of a cue track."""
    if not record.get("id"):
        start = record.get("start")
        record["id"] = short_hash(
            "path|" + library.relative(record.get("path")) + ("|" + repr(start) if start is not None else "")
        )
    return {key: value for key, value in record.items() if value is not None}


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


class Progress:
    """progress.txt: a whole percentage as soon as it goes up, and at least
    every HEARTBEAT seconds a value, with two decimals when the whole
    percentage did not change. It never goes back, and the file is written
    only when its text changes: over SMB each write is a round trip."""

    HEARTBEAT = 10

    def __init__(self, progress_file, clock=time.monotonic):
        self.file = progress_file
        self.clock = clock
        self.text = None
        self.written = clock()
        self.whole = None

    def write(self, text):
        if text == self.text:
            return
        self.file.seek(0)
        self.file.write(text)
        self.file.truncate()
        self.file.flush()
        self.text = text
        self.written = self.clock()

    def phase(self):
        """Starts counting again, as the lookup does after the scan."""
        self.whole = None

    def update(self, done, total, prefix=""):
        percent = done / total * 100 if total else 100.0
        whole = int(percent)
        if self.whole is None or whole > self.whole:
            self.whole = whole
            self.write(prefix + str(whole))
        elif self.clock() - self.written >= self.HEARTBEAT:
            # floor, so 99.999 shows as 99.99 and never as 100
            self.write(prefix + "{:.2f}".format(math.floor(percent * 100) / 100))


class LookupProgress:
    """While the lookup runs: progress.txt, as lookup:<percent> of its
    current step, and lookup-progress.json, what it does (the step, the
    source asked, how many artists and albums are done and found, the one
    asked about now and the sources left out). The JSON is written at most
    once every INTERVAL seconds, at once when the step or the sources
    change, and only when it changes; it is removed when the lookup ends."""

    FILE = "lookup-progress.json"
    INTERVAL = 1.0

    def __init__(self, destpath, progress, clock=time.monotonic):
        self.path = os.path.join(destpath, self.FILE)
        self.progress = progress
        self.clock = clock
        self.step = None
        self.text = None
        self.written = None

    def __call__(self, status, force=False):
        if status.step != self.step:
            # each step counts from 0 again
            self.step = status.step
            self.progress.phase()
            force = True
        if status.step == "searching":
            self.progress.update(status.done, status.total, "lookup:")
        else:
            self.progress.update(round(status.part * 10000), 10000, "lookup:")
        now = self.clock()
        if not force and self.written is not None and now - self.written < self.INTERVAL:
            return
        text = json.dumps(status.as_dict(), ensure_ascii=False)
        if text == self.text:
            return
        partial = self.path + ".partial"
        try:
            with open(partial, "w", encoding="utf-8") as output:
                output.write(text)
            os.replace(partial, self.path)
        except OSError as error:
            log.debug("Cannot write %s: %s", self.path, error)
            return
        self.text = text
        self.written = now

    def remove(self):
        for path in (self.path, self.path + ".partial"):
            try:
                os.remove(path)
            except OSError:
                pass


def update_info(progress, scanned, countfiles, start, show_info):
    progress.update(scanned, countfiles)
    percent = int(scanned / countfiles * 100) if countfiles else 100
    if countfiles > 100 and scanned % max(1, countfiles // 100) == 0 and show_info:
        elapsed = time.time() - start
        eta = (elapsed / percent) * 100 - elapsed if percent else 0
        sys.stdout.write(
            "{}% done, ETA: {}\r".format(percent, Time.ums(eta, False))
        )
        sys.stdout.flush()


def _relative(path):
    """A path as a folder test sees it: `/`, no leading slash."""
    return path.replace("\\", "/").lstrip("/")


def scanned_folders(rootpath, only):
    """The folders to walk, within rootpath, and their prefixes: all of it,
    or the `only` ones that exist. A folder outside rootpath is an error."""
    if not only:
        return [(rootpath, "")], [""]
    folders, prefixes = [], []
    for folder in only:
        absolute = os.path.abspath(os.path.join(rootpath, folder))
        if os.path.commonpath([absolute, rootpath]) != rootpath:
            raise ValueError("not inside the scanned directory: {}".format(folder))
        relative = _relative(absolute[len(rootpath):])
        prefixes.append(relative + "/" if relative else "")
        if os.path.isdir(absolute):
            folders.append((absolute, relative))
    return folders, prefixes


def within(folder, prefixes):
    """Whether a folder (relative, no trailing slash) is one of the
    prefixes or inside one."""
    return any((folder + "/").startswith(prefix) for prefix in prefixes)


def walk(starts, previous, fast, report):
    """The audio and cue files of each folder, as {"mtime", "files"} by
    relative folder. Each file is stat'ed, unless `fast` and the folder's own
    time is the one the last scan saw."""
    found = {}
    stack = list(starts)
    began = time.monotonic()
    while stack:
        absolute, relative = stack.pop()
        try:
            folder_time = int(os.stat(absolute).st_mtime)
            entries = list(os.scandir(absolute))
        except OSError as error:
            report(absolute, error)
            continue
        files = []
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append((entry.path, relative + "/" + entry.name if relative else entry.name))
                elif entry.name.casefold().endswith(AUDIO_EXTENSIONS + (CUE_EXTENSION,)) and entry.is_file():
                    files.append(entry)
            except OSError as error:
                report(entry.path, error)
        if not files:
            continue
        before = previous.get(relative)
        if fast and before and before.get("mtime") == folder_time:
            signatures = before["files"]
            log.debug("Folder '%s': same folder time, %d files not checked", relative, len(signatures))
        else:
            signatures = {}
            for entry in files:
                try:
                    signatures[entry.name] = state_store.signature(entry.stat())
                except OSError as error:
                    report(entry.path, error)
        found[relative] = {"mtime": folder_time, "files": signatures, "path": absolute}
    log.debug("Walked %d folders with audio or cue files in %.2f s", len(found), time.monotonic() - began)
    return found


def why_changed(name, folder, known, forced=None):
    """Why a folder is parsed again, or None when it is not; `forced` is
    the reason to parse it anyway."""
    if forced:
        return forced
    if known is None:
        return "new folder"
    if known["files"] == folder["files"]:
        return None
    before, now = known["files"], folder["files"]
    added = sorted(set(now) - set(before))
    gone = sorted(set(before) - set(now))
    edited = sorted(file for file in set(now) & set(before) if now[file] != before[file])
    parts = []
    for label, files in (("added", added), ("removed", gone), ("changed", edited)):
        if files:
            shown = ", ".join(files[:5]) + (" and {} more".format(len(files) - 5) if len(files) > 5 else "")
            parts.append("{} {}".format(label, shown))
    return "; ".join(parts)


def parse_folder(folder, rootpath, report):
    """The tracks of one folder, and the files that could not be read."""
    names = sorted(folder["files"])
    audio = [os.path.join(folder["path"], name) for name in names if name.casefold().endswith(AUDIO_EXTENSIONS)]
    cues = [os.path.join(folder["path"], name) for name in names if name.casefold().endswith(CUE_EXTENSION)]
    claims = read_cue_sheets(cues, audio, report)
    for audio_file, (_sheet, cue_name, disc) in claims.items():
        log.debug("Cue sheet splits '%s' (FILE \"%s\", disc %s)", audio_file, cue_name, disc)
    tracks, failed = [], []
    folder_began = time.monotonic()
    slowest = (0.0, None)
    for filename in audio:
        began = time.monotonic()
        try:
            parser, track_module = parser_for(filename)
            record = parse_file(filename, parser, track_module, rootpath)
            if record is not None:
                made = [with_id(track) for track in expand(record, claims.get(filename))]
                tracks.extend(made)
            else:
                log.debug("Skipped '%s': not a file mutagen knows", filename)
        except Exception as error:
            report(filename, error)
            failed.append(os.path.basename(filename))
        took = time.monotonic() - began
        if took > slowest[0]:
            slowest = (took, os.path.basename(filename))
        yield None
    folder["tracks"] = tracks
    folder["failed"] = failed
    folder["took"] = time.monotonic() - folder_began
    folder["slowest"] = slowest


def write_collection(destpath, state, generated):
    """Writes the collection from the state: the scanned tracks and the
    IDs found by lookup."""
    began = time.monotonic()
    folders = {name: {"tracks": entry["tracks"], "added": entry["added"]} for name, entry in state["folders"].items()}
    document, duplicates = library.build(folders, state["lookups"], generated)
    built = time.monotonic()
    path = os.path.join(destpath, OUTPUT_FILE)
    state_store.write_json(path, document)
    log.debug(
        "Wrote %s (%d bytes): built in %.2f s, written in %.2f s",
        path, os.path.getsize(path), built - began, time.monotonic() - built,
    )
    return document, duplicates


def save_state(destpath, state):
    began = time.monotonic()
    state_store.save(destpath, state)
    path = os.path.join(destpath, state_store.STATE_FILE)
    log.debug("Wrote %s (%d bytes) in %.2f s", path, os.path.getsize(path), time.monotonic() - began)


def print_summary(document, state, duplicates):
    tracks = sum(len(album["tracks"]) for album in document["albums"].values())
    print("Collection: {} tracks, {} albums, {} artists".format(tracks, len(document["albums"]), len(document["artists"])))
    for kind, counts in library.coverage(document, state["lookups"]).items():
        print(
            "MusicBrainz IDs of {}: {} from tags, {} from lookups, {} missing".format(
                kind, counts["tags"], counts["lookup"], counts["missing"]
            )
        )
    failed = sum(len(entry.get("failed", [])) for entry in state["folders"].values())
    if failed:
        print("Files that could not be read: {}".format(failed))
    if duplicates:
        print("Tracks that share an ID with another track: {}".format(duplicates))


def run_lookup(destpath, state, document, sources, progress, logger):
    """Looks up the missing MusicBrainz IDs and writes the collection again
    when it found any. A failure stops the lookup, never the scan."""
    if not isinstance(sources, lookup.Sources):
        sources = lookup.Sources([sources])
    if not sources.sources:
        print("No MusicBrainz IDs looked up: every web service is skipped and there is no canonical data")
        return document
    now = int(time.time() * 1000)
    todo = len(lookup.candidates(document, state["lookups"], now, sources.refreshed, sources.names))
    if not todo:
        return document
    print("Looking up {} MusicBrainz IDs with {}".format(todo, ", ".join(sources.names)))
    writer = LookupProgress(destpath, progress)
    status = lookup.Status(writer)

    found = 0
    began = time.monotonic()
    try:
        found = lookup.run(document, state["lookups"], sources, now, status=status)
    except lookup.LookupUnavailable as error:
        print("MusicBrainz ID lookup stopped, trying again at the next scan: {}".format(error), file=sys.stderr)
        logger.warning("MusicBrainz ID lookup stopped: %s", error)
    finally:
        writer.remove()
    log.debug("Lookup took %.1f s", time.monotonic() - began)
    save_state(destpath, state)
    document, _duplicates = write_collection(destpath, state, document["generated"])
    print("Found {} MusicBrainz IDs".format(found))
    return document


def scan(rootpath, destpath, show_info=False, logger=None, only=None, full=False,
         fast=False, lookups=True, lookup_only=False, sources=None, canonical=None, skip=()):
    """Scans rootpath; with `only`, just those folders in it, keeping the
    rest of the last scan. IDs are looked up in the canonical data in the
    folder canonical (by default secure/musicbrainz-canonical in destpath),
    else with the web services, but for those named in skip. Returns the
    collection as written."""
    logger = logger or logging.getLogger(__name__)
    os.makedirs(destpath, exist_ok=True)
    rootpath = os.path.abspath(rootpath)
    report = lambda path, error: report_error(path, error, logger)
    if sources is None:
        canonical = canonical or os.path.join(destpath, *DEFAULT_CANONICAL)
        sources = lookup.configured(version(), canonical, skip=skip)

    log.debug(
        "Scanning '%s' into '%s' (only=%s, full=%s, fast=%s, lookups=%s, lookup_only=%s)",
        rootpath, destpath, only, full, fast, lookups, lookup_only,
    )
    with state_store.Lock(destpath):
        log.debug("Locked %s", os.path.join(destpath, state_store.LOCK_FILE))
        # --full parses every file again, but keeps when each folder was
        # first seen and the IDs found by lookup
        previous = state_store.load(destpath)
        state = previous or state_store.empty()
        initial = bool(state.get("initial"))
        if previous is None:
            log.debug("No earlier scan: every folder is new")
        else:
            log.debug(
                "Earlier scan: %d folders%s", len(previous["folders"]),
                ", not yet completed: resuming the first scan" if initial else "",
            )
        # left by a scanner that was stopped
        LookupProgress(destpath, None).remove()
        with open(os.path.join(destpath, "progress.txt"), "w", encoding="utf-8") as progress_file:
            progress = Progress(progress_file)
            if lookup_only:
                if previous is None:
                    raise ValueError("there is no earlier scan to look up IDs for")
                document, duplicates = write_collection(destpath, state, int(time.time() * 1000))
                document = run_lookup(destpath, state, document, sources, progress, logger)
                progress.write("100")
                print_summary(document, state, duplicates)
                return document

            if only and previous is None:
                only = None
            start = time.time()
            starts, prefixes = scanned_folders(rootpath, only)
            walked = walk(starts, state["folders"], fast and not only, report)
            covered = (lambda folder: within(folder, prefixes)) if only else (lambda folder: True)
            changed = []
            for name, folder in sorted(walked.items()):
                forced = "named with --only" if only else ("--full" if full else None)
                reason = why_changed(name, folder, state["folders"].get(name), forced)
                if reason:
                    changed.append(name)
                    log.debug("Folder '%s' is parsed: %s", name or ".", reason)
            removed = [name for name in state["folders"] if covered(name) and name not in walked]
            for name in removed:
                log.debug("Folder '%s' is gone: its tracks are removed", name)
            countfiles = sum(
                1 for name in changed for file in walked[name]["files"] if file.casefold().endswith(AUDIO_EXTENSIONS)
            )
            print("Found {} folders, {} changed and {} removed, in {}".format(
                len(walked), len(changed), len(removed), Time.ums(time.time() - start, False)))
            print("Starting scan for {0} media files in '{1}'".format(
                countfiles, rootpath if not only else "', '".join(only)))

            now = int(time.time() * 1000)
            scanned = 0
            update_info(progress, 0, countfiles, start, show_info)
            parse_began = last_save = time.monotonic()
            try:
                scanned = parse_changed(
                    changed, walked, state, rootpath, report, progress, start, show_info,
                    countfiles, initial, now, parse_began, last_save, destpath,
                )
            except BaseException:
                # stopped (Ctrl+C) or failed: keep the folders parsed so far
                save_state(destpath, state)
                log.debug("Saved the folders parsed so far before stopping")
                raise
            for name in removed:
                del state["folders"][name]
            state.pop("initial", None)
            update_info(progress, countfiles, countfiles, start, show_info)

            log.debug("Parsed %d files in %s", countfiles, duration_text(time.monotonic() - parse_began))
            document, duplicates = write_collection(destpath, state, now)
            save_state(destpath, state)
            print("Done scanning, time taken: {0}".format(Time.ums(time.time() - start, False)))
            if lookups:
                document = run_lookup(destpath, state, document, sources, progress, logger)
                progress.write("100")
            print_summary(document, state, duplicates)
            return document


def parse_changed(changed, walked, state, rootpath, report, progress, start, show_info,
                  countfiles, initial, now, parse_began, last_save, destpath):
    """Parses the changed folders into the state, saving it at least every
    SAVE_INTERVAL seconds. Returns the number of files parsed."""
    scanned = 0
    for number, name in enumerate(sorted(changed), start=1):
        folder = walked[name]
        for _ in parse_folder(folder, rootpath, report):
            scanned += 1
            update_info(progress, scanned, countfiles, start, show_info)
        if log.isEnabledFor(logging.DEBUG):
            took, slow_file = folder["slowest"]
            log.debug(
                "Folder %d of %d '%s': %d files, %d tracks%s in %.1f s%s; %d of %d files done, about %s left",
                number, len(changed), name or ".",
                sum(1 for file in folder["files"] if file.casefold().endswith(AUDIO_EXTENSIONS)),
                len(folder["tracks"]),
                ", {} unreadable".format(len(folder["failed"])) if folder["failed"] else "",
                folder["took"],
                " (slowest {} ms: {})".format(int(took * 1000), slow_file) if slow_file else "",
                scanned, countfiles,
                time_left(time.monotonic() - parse_began, scanned, countfiles),
            )
        before = state["folders"].get(name)
        added = before["added"] if before else (folder["mtime"] * 1000 if initial else now)
        state["folders"][name] = {
            "mtime": folder["mtime"],
            "files": folder["files"],
            "added": added,
            "tracks": folder["tracks"],
            "failed": folder["failed"],
        }
        if time.monotonic() - last_save >= SAVE_INTERVAL:
            save_state(destpath, state)
            last_save = time.monotonic()
            log.debug("Saved progress: %d of %d folders parsed", number, len(changed))
    return scanned


def configure_logging(debug, logfile="scanner.log"):
    """Errors and warnings go to the log file; with --debug, the step by
    step messages go to stdout, and never to the file."""
    logging.basicConfig(filename=logfile, level=logging.INFO)
    for handler in logging.getLogger().handlers:
        handler.setLevel(logging.INFO)
    log.setLevel(logging.DEBUG if debug else logging.INFO)
    if debug:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))
        handler.setLevel(logging.DEBUG)
        log.addHandler(handler)


# Exit code when another scan holds the lock: EX_TEMPFAIL, try again later.
EXIT_LOCKED = 75


def main(argv=None):
    # a caller such as node-mp3stream reads stdout through a pipe, which
    # Python fills in blocks: every line would come only at the end
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser(
        description=(
            "Scans a directory for music files and writes the collection "
            "as JSON to an optional destination directory"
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
    parser.add_argument(
        "--only",
        metavar="folder",
        action="append",
        help=(
            "scan only this folder of scanpath, and keep the rest of the "
            "last scan; can be given more than once"
        ),
    )
    parser.add_argument("--full", action="store_true", help="parse every file, ignoring the last scan")
    parser.add_argument(
        "--fast",
        action="store_true",
        help="trust folder times: skips checking each file, but misses tags edited in place",
    )
    parser.add_argument("--no-lookup", action="store_true", help="do not look up missing MusicBrainz IDs")
    parser.add_argument(
        "--lookup-only",
        action="store_true",
        help="do not scan; only look up missing MusicBrainz IDs for the last scan",
    )
    parser.add_argument(
        "--canonical",
        metavar="folder",
        help=(
            "folder with the MetaBrainz canonical data dump to look up IDs in, "
            "without network (default: secure/musicbrainz-canonical in the destination)"
        ),
    )
    parser.add_argument(
        "--skip",
        action="append",
        choices=lookup.WEB_SERVICES,
        default=[],
        metavar="service",
        help=(
            "do not ask this web service to look up IDs: {}; give it once per "
            "service".format(", ".join(lookup.WEB_SERVICES))
        ),
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="log every step to stdout: folders, files, lookups and timings",
    )
    args = parser.parse_args(argv)
    if args.lookup_only and (args.no_lookup or args.only or args.full):
        parser.error("--lookup-only cannot be combined with --no-lookup, --only or --full")

    rootpath = os.path.abspath(args.scanpath)
    if not os.path.isdir(rootpath):
        parser.error("scanpath is not a directory: {}".format(args.scanpath))
    destpath = os.path.abspath(args.destpath or args.scanpath)
    configure_logging(args.debug)
    print("scanner.py {}".format(version()))
    try:
        scan(
            rootpath,
            destpath,
            show_info=args.stdout == "True",
            only=args.only,
            full=args.full,
            fast=args.fast,
            lookups=not args.no_lookup,
            lookup_only=args.lookup_only,
            canonical=args.canonical,
            skip=args.skip,
        )
    except state_store.LockError as error:
        print("Error: {}".format(error), file=sys.stderr)
        return EXIT_LOCKED
    except ValueError as error:
        print("Error: {}".format(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
