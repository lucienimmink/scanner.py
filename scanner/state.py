# -*- coding: utf8 -*-
"""What the last scan found, so the next one parses only what changed, and
the lock that keeps two scans of one destination apart.

A scan on the NAS and one from a desktop over SMB may share a destination,
so paths are relative to the scanned folder with `/`, and file times are
whole seconds: SMB reports them less precisely than the NAS' own disk.
"""

import json
import os
import socket
import time

STATE_FILE = ".scanner-state.json"
LOCK_FILE = ".scanner.lock"
STATE_VERSION = 1
# a lock this old is left over from a scan that never ended
STALE_LOCK_SECONDS = 24 * 60 * 60


def signature(stat_result):
    """What tells a changed file: its size and its time in whole seconds."""
    return [stat_result.st_size, int(stat_result.st_mtime)]


def empty():
    # "initial" stays until the first scan completes, so a first scan that
    # was stopped and resumed still dates its folders by their own time
    return {"version": STATE_VERSION, "initial": True, "folders": {}, "lookups": {"artists": {}, "albums": {}}}


def load(destpath):
    """The state of the last scan, or None without one."""
    path = os.path.join(destpath, STATE_FILE)
    try:
        with open(path, encoding="utf-8") as state_file:
            state = json.load(state_file)
    except FileNotFoundError:
        return None
    if state.get("version") != STATE_VERSION:
        return None
    state.setdefault("folders", {})
    state.setdefault("lookups", {}).setdefault("artists", {})
    state["lookups"].setdefault("albums", {})
    return state


def write_json(path, data):
    """Writes at once: a reader never sees half a file."""
    partial = path + ".partial"
    with open(partial, "w", encoding="utf-8") as output:
        json.dump(data, output, ensure_ascii=False, separators=(",", ":"))
    os.replace(partial, path)


def save(destpath, state):
    write_json(os.path.join(destpath, STATE_FILE), state)


class LockError(Exception):
    pass


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


class Lock:
    """Only one scan of a destination at a time, also across machines."""

    def __init__(self, destpath):
        self.path = os.path.join(destpath, LOCK_FILE)
        self.held = False

    def _stale(self):
        try:
            with open(self.path, encoding="utf-8") as lock_file:
                owner = json.load(lock_file)
        except (OSError, ValueError):
            owner = {}
        try:
            age = time.time() - os.path.getmtime(self.path)
        except OSError:
            return False
        if age > STALE_LOCK_SECONDS:
            return True
        if owner.get("host") == socket.gethostname() and isinstance(owner.get("pid"), int):
            return not _alive(owner["pid"])
        return False

    def __enter__(self):
        for _attempt in range(2):
            try:
                handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._stale():
                    os.remove(self.path)
                    continue
                raise LockError(
                    "another scan is using this destination; remove {} if it is not".format(self.path)
                )
            with os.fdopen(handle, "w", encoding="utf-8") as lock_file:
                json.dump({"host": socket.gethostname(), "pid": os.getpid(), "started": int(time.time())}, lock_file)
            self.held = True
            return self
        raise LockError("cannot lock {}".format(self.path))

    def __exit__(self, *_exc):
        if self.held:
            try:
                os.remove(self.path)
            except FileNotFoundError:
                pass
            self.held = False
        return False
