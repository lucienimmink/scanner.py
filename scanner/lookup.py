# -*- coding: utf8 -*-
"""Finds the MusicBrainz IDs of artists and albums whose tags have none, by
name. Only an exact match counts: a guess can name the wrong artist.

MusicBrainz allows one request a second, counted here from the previous
answer, and asks for a User-Agent naming the program. When it is busy it
answers 503, also when it sheds search load for everyone, with a
Retry-After of a second that is too short then: retries back off
exponentially, at least as long as Retry-After, and after a 503 requests
are further apart until answers come again.
"""

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from scanner._utils import time_left

API = "https://musicbrainz.org/ws/2/"
PROJECT = "https://github.com/lucienimmink/scanner.py"
# a name that was not found is searched again after this many days
MISS_RETRY_DAYS = 30
RETRY_STATUS = (429, 502, 503, 504)
# 1, 2, 4 … 60 seconds: about two minutes before the lookup stops
RETRIES = 7
MAX_RETRY_DELAY = 60
# after a 503 the time between requests doubles up to this, and shrinks back
# by SPEED_UP with each answer
MAX_INTERVAL = 8.0
SPEED_UP = 0.9
DAY_MS = 24 * 60 * 60 * 1000

log = logging.getLogger("scanner.lookup")


class LookupUnavailable(Exception):
    """MusicBrainz cannot be reached: the lookup stops until the next scan."""


def escape(value):
    return re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", str(value))


def _fetch(url, headers, timeout=10):
    """GET url: (status, headers, body)."""
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def _retry_delay(retry_after, retry):
    """Exponential, and at least Retry-After (in seconds; a date counts as
    none)."""
    delay = 2 ** retry
    if retry_after:
        try:
            delay = max(delay, float(retry_after))
        except ValueError:
            pass
    return min(delay, MAX_RETRY_DELAY)


class MusicBrainz:
    def __init__(self, version, fetch=_fetch, sleep=time.sleep, clock=time.monotonic, interval=1.0):
        self.headers = {
            "User-Agent": "scanner.py/{} ( {} )".format(version, PROJECT),
            "Accept": "application/json",
        }
        self.fetch = fetch
        self.sleep = sleep
        self.clock = clock
        self.base_interval = interval
        self.interval = interval
        self.last = None

    def _get(self, entity, query):
        url = API + entity + "/?" + urllib.parse.urlencode({"query": query, "fmt": "json", "limit": 10})
        for retry in range(RETRIES + 1):
            if self.last is not None:
                wait = self.interval - (self.clock() - self.last)
                if wait > 0:
                    self.sleep(wait)
            began = self.clock()
            try:
                status, headers, body = self.fetch(url, self.headers)
            except (OSError, urllib.error.URLError) as error:
                self.last = self.clock()
                if retry == RETRIES:
                    raise LookupUnavailable(str(error)) from error
                delay = _retry_delay(None, retry)
                log.debug("GET %s failed (%s); retrying in %.1f s", url, error, delay)
                self.sleep(delay)
                continue
            # the next request waits a second from this answer: MusicBrainz
            # can take seconds to answer, and counts from there
            self.last = self.clock()
            log.debug("GET %s: HTTP %s in %d ms", url, status, (self.last - began) * 1000)
            if status in RETRY_STATUS:
                headers = headers or {}
                self.interval = min(self.interval * 2, MAX_INTERVAL)
                if retry == RETRIES:
                    reason = headers.get("X-RateLimit-Who")
                    raise LookupUnavailable("MusicBrainz is busy (HTTP {}{}) and stayed so for {} tries".format(
                        status, ", " + reason if reason else "", RETRIES + 1))
                delay = _retry_delay(headers.get("Retry-After"), retry)
                log.debug("Retrying in %.1f s; requests now %.1f s apart", delay, self.interval)
                self.sleep(delay)
                continue
            self.interval = max(self.base_interval, self.interval * SPEED_UP)
            if status == 200:
                return json.loads(body)
            # a query MusicBrainz does not take: nothing found
            return {}
        return {}

    def artist(self, name):
        """The ID of the artist with exactly this name, or None."""
        result = self._get("artist", 'artist:"{}"'.format(escape(name)))
        for candidate in result.get("artists") or []:
            if (candidate.get("name") or "").casefold() == name.casefold():
                return candidate.get("id")
        return None

    def release(self, credit, title):
        """The ID of a release with exactly this title and artist credit."""
        result = self._get("release", 'release:"{}" AND artist:"{}"'.format(escape(title), escape(credit)))
        for candidate in result.get("releases") or []:
            named = "".join(
                (part.get("name") or "") + (part.get("joinphrase") or "")
                for part in candidate.get("artist-credit") or []
            )
            if (candidate.get("title") or "").casefold() == title.casefold() and named.casefold() == credit.casefold():
                return candidate.get("id")
        return None


def _due(entry, now):
    """Whether a key is to be searched: never searched, or not found more
    than MISS_RETRY_DAYS ago."""
    if not entry:
        return True
    if entry.get("mbid"):
        return False
    return now - (entry.get("checked") or 0) > MISS_RETRY_DAYS * DAY_MS


def candidates(document, lookups, now):
    """The artists and albums to search for: (kind, key, entry)."""
    found = []
    for key, artist in document["artists"].items():
        if not artist.get("mbid") and _due(lookups["artists"].get(key), now):
            found.append(("artists", key, artist))
    for key, album in document["albums"].items():
        if not album.get("mbid") and album.get("title") and album.get("credit") and _due(lookups["albums"].get(key), now):
            found.append(("albums", key, album))
    return found


def run(document, lookups, musicbrainz, now, progress=lambda done, total: None):
    """Searches MusicBrainz for what has no ID, storing each answer in
    lookups and in the document as it comes. Returns the number found;
    raises LookupUnavailable when MusicBrainz cannot be reached, keeping
    what was found until then."""
    todo = candidates(document, lookups, now)
    found = 0
    began = time.monotonic()
    for done, (kind, key, entry) in enumerate(todo, start=1):
        if kind == "artists":
            mbid = musicbrainz.artist(entry["name"])
        else:
            mbid = musicbrainz.release(entry["credit"], entry["title"])
        lookups[kind][key] = {"mbid": mbid, "checked": now}
        log.debug(
            "%s %d of %d, %s: %s; about %s left",
            "Artist" if kind == "artists" else "Album",
            done, len(todo),
            entry["name"] if kind == "artists" else "{} - {}".format(entry["credit"], entry["title"]),
            mbid or "not found",
            time_left(time.monotonic() - began, done, len(todo)),
        )
        if mbid:
            entry["mbid"] = mbid
            found += 1
        progress(done, len(todo))
    return found
