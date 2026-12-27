# -*- coding: utf8 -*-
"""Finds the MusicBrainz IDs of artists and albums whose tags have none, by
name. Only an exact match counts: a guess can name the wrong artist.

The IDs come from up to four sources, asked in turn until one finds the ID:

- the MetaBrainz canonical data dump (canonical_musicbrainz_data.csv), when
  it is in the canonical folder: on disk, so no request goes out for what
  it has.
- ListenBrainz's MBID mapper, with a user token (LISTENBRAINZ_TOKEN). It
  matches a track (artist, title and album), so it runs on its own servers
  and keeps answering while MusicBrainz sheds search load.
- MusicBrainz search.
- Last.fm, with an API key (LASTFM_API_KEY). Its IDs are at times out of
  date, so it comes last.

Each web service sends one request a second (Last.fm two), counted from the
previous answer, with a User-Agent naming the program. When a source is busy
(429, 5xx; MusicBrainz also answers 503 when it sheds search load for
everyone, with a Retry-After of a second that is too short then), retries
back off exponentially, at least as long as Retry-After, and requests are
further apart until answers come again. A source that stays busy, cannot be
reached or refuses its key is left out for the rest of the lookup; the
lookup stops only when every source is.
"""

import csv
import itertools
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import sqlite3
except ImportError:  # a Python built without it reads the CSV whole
    sqlite3 = None

from scanner._utils import duration_text, time_left
from scanner.library import is_year_edition

PROJECT = "https://github.com/lucienimmink/scanner.py"
# a name that was not found is searched again after this many days
MISS_RETRY_DAYS = 30
RETRY_STATUS = (429, 502, 503, 504)
# 1, 2, 4 … 60 seconds: about two minutes before a source is left out
RETRIES = 7
MAX_RETRY_DELAY = 60
# after a busy answer the time between requests doubles up to this, and
# shrinks back by SPEED_UP with each answer
MAX_INTERVAL = 8.0
SPEED_UP = 0.9
DAY_MS = 24 * 60 * 60 * 1000
# the tracks ListenBrainz is asked about for one artist or album
MAX_RECORDINGS = 2

log = logging.getLogger("scanner.lookup")


class LookupUnavailable(Exception):
    """A source cannot be used: it is left out until the next scan."""


def escape(value):
    return re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", str(value))


def _same(a, b):
    return (a or "").casefold() == (b or "").casefold()


def _fetch(url, headers, timeout=10):
    """GET url: (status, headers, body)."""
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def _seconds(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _retry_delay(retry_after, retry):
    """Exponential, and at least Retry-After (in seconds; a date counts as
    none)."""
    delay = 2 ** retry
    seconds = _seconds(retry_after)
    if seconds is not None:
        delay = max(delay, seconds)
    return min(delay, MAX_RETRY_DELAY)


class Source:
    """A web service asked one request at a time, with pacing and retries.
    Subclasses give name, artist() and release()."""

    name = "source"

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
        # a wait the service asked for, longer than the interval
        self.hold = 0.0

    def _shown(self, url):
        """The URL as logged."""
        return url

    def _retry_after(self, headers):
        return headers.get("Retry-After")

    def _hold(self, headers):
        """Seconds the next request has to wait, as the answer says."""
        return 0.0

    def _verdict(self, status, data):
        """"ok", "retry" or "refused" for an answer, with data its JSON."""
        if status in RETRY_STATUS:
            return "retry"
        return "ok"

    def _busy_reason(self, status, headers):
        return "HTTP {}".format(status)

    def _get(self, url):
        """The JSON of the answer; {} for an answer with nothing usable.
        Raises LookupUnavailable when the service stays busy, cannot be
        reached or refuses the request."""
        shown = self._shown(url)
        for retry in range(RETRIES + 1):
            if self.last is not None:
                wait = max(self.interval, self.hold) - (self.clock() - self.last)
                if wait > 0:
                    self.sleep(wait)
                self.hold = 0.0
            began = self.clock()
            try:
                status, headers, body = self.fetch(url, self.headers)
            except (OSError, urllib.error.URLError) as error:
                self.last = self.clock()
                if retry == RETRIES:
                    raise LookupUnavailable("{} cannot be reached: {}".format(self.name, error)) from error
                delay = _retry_delay(None, retry)
                log.debug("GET %s failed (%s); retrying in %.1f s", shown, error, delay)
                self.sleep(delay)
                continue
            # the next request waits from this answer: a service can take
            # seconds to answer, and counts from there
            self.last = self.clock()
            headers = headers or {}
            log.debug("GET %s: HTTP %s in %d ms", shown, status, (self.last - began) * 1000)
            try:
                data = json.loads(body) if body else {}
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            self.hold = self._hold(headers)
            verdict = self._verdict(status, data)
            if verdict == "refused":
                detail = data.get("message") or data.get("error")
                raise LookupUnavailable("{} refused the request (HTTP {}{})".format(
                    self.name, status, ": {}".format(detail) if detail else ""))
            if verdict == "retry":
                self.interval = min(self.interval * 2, MAX_INTERVAL)
                if retry == RETRIES:
                    raise LookupUnavailable("{} is busy ({}) and stayed so for {} tries".format(
                        self.name, self._busy_reason(status, headers), RETRIES + 1))
                delay = _retry_delay(self._retry_after(headers), retry)
                log.debug("Retrying in %.1f s; requests now %.1f s apart", delay, self.interval)
                self.sleep(delay)
                continue
            self.interval = max(self.base_interval, self.interval * SPEED_UP)
            # a request the service does not take: nothing found
            return data if status == 200 else {}
        return {}


class MusicBrainz(Source):
    name = "MusicBrainz"
    API = "https://musicbrainz.org/ws/2/"

    def _busy_reason(self, status, headers):
        reason = headers.get("X-RateLimit-Who")
        return "HTTP {}{}".format(status, ", " + reason if reason else "")

    def _search(self, entity, query):
        return self._get(self.API + entity + "/?" + urllib.parse.urlencode({"query": query, "fmt": "json", "limit": 10}))

    def artist(self, name, recordings=()):
        """The ID of the artist with exactly this name, or None."""
        result = self._search("artist", 'artist:"{}"'.format(escape(name)))
        for candidate in result.get("artists") or []:
            if _same(candidate.get("name"), name):
                return candidate.get("id")
        return None

    def release(self, credit, title, recordings=()):
        """The ID of a release with exactly this title and artist credit."""
        result = self._search("release", 'release:"{}" AND artist:"{}"'.format(escape(title), escape(credit)))
        for candidate in result.get("releases") or []:
            named = "".join(
                (part.get("name") or "") + (part.get("joinphrase") or "")
                for part in candidate.get("artist-credit") or []
            )
            if _same(candidate.get("title"), title) and _same(named, credit):
                return candidate.get("id")
        return None


class ListenBrainz(Source):
    """The MBID mapper: given a track's artist, title and album, the
    recording it matches, with its release and artists. It matches loosely,
    so the names it answers with have to be the ones asked for."""

    name = "ListenBrainz"
    API = "https://api.listenbrainz.org/1/metadata/lookup/"

    def __init__(self, version, token, **options):
        super().__init__(version, **options)
        self.headers["Authorization"] = "Token {}".format(token)

    def _retry_after(self, headers):
        return headers.get("X-RateLimit-Reset-In") or headers.get("Retry-After")

    def _hold(self, headers):
        if str(headers.get("X-RateLimit-Remaining")) == "0":
            return _seconds(headers.get("X-RateLimit-Reset-In")) or 0.0
        return 0.0

    def _verdict(self, status, data):
        if status in (401, 403):
            return "refused"
        return super()._verdict(status, data)

    def _match(self, artist, recording, release):
        return self._get(self.API + "?" + urllib.parse.urlencode(
            {"artist_name": artist, "recording_name": recording, "release_name": release}))

    def artist(self, name, recordings=()):
        """The ID of the artist with exactly this name, from a track
        credited to them: (artist credit, title, album title)."""
        for credit, recording, release in recordings[:MAX_RECORDINGS]:
            found = self._match(credit, recording, release)
            mbids = found.get("artist_mbids") or []
            if _same(found.get("artist_credit_name"), name) and len(mbids) == 1:
                return mbids[0]
        return None

    def release(self, credit, title, recordings=()):
        """The ID of a release with exactly this title, from a track of it
        that matched with the artist credit asked for."""
        for track_credit, recording, _release in recordings[:MAX_RECORDINGS]:
            found = self._match(track_credit, recording, title)
            if (found.get("release_mbid") and _same(found.get("release_name"), title)
                    and _same(found.get("artist_credit_name"), track_credit)):
                return found["release_mbid"]
        return None


class LastFm(Source):
    name = "Last.fm"
    API = "https://ws.audioscrobbler.com/2.0/"
    # error codes in the answer: retry for these, give up for those
    BUSY_ERRORS = (8, 11, 16, 29)
    REFUSED_ERRORS = (10, 26)

    def __init__(self, version, api_key, interval=0.5, **options):
        super().__init__(version, interval=interval, **options)
        self.api_key = api_key

    def _shown(self, url):
        return url.replace(urllib.parse.quote_plus(self.api_key), "…")

    def _verdict(self, status, data):
        error = data.get("error")
        if error in self.REFUSED_ERRORS:
            return "refused"
        if error in self.BUSY_ERRORS:
            return "retry"
        return super()._verdict(status, data)

    def _call(self, method, **params):
        params.update({"method": method, "api_key": self.api_key, "format": "json", "autocorrect": 0})
        return self._get(self.API + "?" + urllib.parse.urlencode(params))

    def artist(self, name, recordings=()):
        """The ID Last.fm gives the artist with exactly this name."""
        found = self._call("artist.getinfo", artist=name).get("artist") or {}
        if _same(found.get("name"), name) and found.get("mbid"):
            return found["mbid"]
        return None

    def release(self, credit, title, recordings=()):
        """The ID Last.fm gives the album with exactly this title and artist."""
        found = self._call("album.getinfo", artist=credit, album=title).get("album") or {}
        if _same(found.get("name"), title) and _same(found.get("artist"), credit) and found.get("mbid"):
            return found["mbid"]
        return None


CANONICAL_FILE = "canonical_musicbrainz_data.csv"
INDEX_FILE = "canonical-index.sqlite"
# a new version makes every index be written again
INDEX_VERSION = 1
CANONICAL_COLUMNS = ("id", "artist_credit_id", "artist_mbids", "artist_credit_name", "release_mbid",
                     "release_name", "recording_mbid", "recording_name", "combined_lookup", "score")


def find_canonical(folder):
    """The newest canonical_musicbrainz_data.csv in folder or below it, or
    None. An extracted dump keeps it in a folder of its own."""
    if not folder or not os.path.isdir(folder):
        return None
    found = []
    for directory, _folders, files in os.walk(folder):
        if CANONICAL_FILE in files:
            path = os.path.join(directory, CANONICAL_FILE)
            found.append((os.path.getmtime(path), path))
    return max(found)[1] if found else None


def _mbids(value):
    """The artist MBIDs of a row: a Postgres array ({a,b}) or a list
    separated by commas."""
    return [part.strip().strip('"') for part in (value or "").strip().strip("{}[]").split(",") if part.strip()]


class Canonical:
    """The MetaBrainz canonical data dump: every recording with its
    canonical release and artist credit.

    Parsing the CSV takes minutes on a slow machine, so the first lookup
    after a new dump writes an index of it next to it (canonical-index.sqlite),
    and later lookups ask that. Without sqlite3, or when the index cannot be
    written, each lookup reads the CSV once, keeping only the rows of the
    names asked about."""

    name = "canonical data"

    def __init__(self, path):
        self.path = path
        self.index_path = os.path.join(os.path.dirname(path), INDEX_FILE)
        self.artists = {}
        self.releases = {}
        self.error = None

    @property
    def modified(self):
        """When the dump was put in place, in ms."""
        return int(os.path.getmtime(self.path) * 1000)

    def _rows(self, report=None):
        """(artist credit, its artist MBIDs, release MBID, release name,
        score) of each row of the CSV; report, when given, is told how much
        of the file is read, from 0 to 1, every 0.1 %."""
        csv.field_size_limit(1 << 24)
        with open(self.path, "rb") as source:
            size = os.fstat(source.fileno()).st_size or 1

            def lines():
                read = 0
                step = max(1, size // 1000)
                next_report = 0
                for line in source:
                    read += len(line)
                    if report and read >= next_report:
                        report(read / size)
                        next_report = read + step
                    yield line.decode("utf-8", "replace")

            reader = csv.reader(lines())
            first = next(reader, None)
            columns = first if first and "artist_credit_name" in first else list(CANONICAL_COLUMNS)
            at = [columns.index(name) for name in
                  ("artist_credit_name", "artist_mbids", "release_mbid", "release_name", "score")]
            width = max(at)
            body = reader if columns is first else itertools.chain([first] if first else [], reader)
            for row in body:
                if len(row) <= width:
                    continue
                try:
                    score = int(row[at[4]])
                except ValueError:
                    score = 0
                yield row[at[0]], row[at[1]], row[at[2]], row[at[3]], score

    def prepare(self, todo, status=None):
        """Finds the artists and albums in todo, (kind, key, entry) as
        candidates() gives them, in the index or else in the CSV. status,
        when given, is told how far indexing or reading the CSV is."""
        self.status = status or Status()
        wanted_artists = set()
        # (release title, artist credit) -> the albums with that title and credit
        wanted_releases = {}
        for kind, key, entry in todo:
            if kind == "artists":
                wanted_artists.add(entry["name"].casefold())
                continue
            credits = {entry["credit"]}
            if entry.get("compilation"):
                # a compilation's recordings carry their own artists
                credits.update(track["credit"] for track in entry.get("tracks") or [] if track.get("credit"))
            for credit in credits:
                wanted_releases.setdefault((entry["title"].casefold(), credit.casefold()), set()).add(key)
        began = time.monotonic()
        try:
            index = self._index()
            if index is not None:
                with index:
                    artists, votes = self._ask(index, wanted_artists, wanted_releases)
                log.debug("Asked the canonical index in %.1f s", time.monotonic() - began)
            else:
                artists, votes = self._read(wanted_artists, wanted_releases)
                log.debug("Read %s in %.1f s", self.path, time.monotonic() - began)
        except (OSError, csv.Error, ValueError) as error:
            self.error = "the canonical data cannot be read: {}".format(error)
            return
        # one name of two artists is no match: a guess can name the wrong one
        self.artists = {name: next(iter(ids)) for name, ids in artists.items() if len(ids) == 1}
        # the release most of the album's recordings name; the more canonical
        # one when that is a tie
        self.releases = {
            album: min(found.items(), key=lambda item: (-item[1][0], item[1][1]))[0]
            for album, found in votes.items()
        }

    @staticmethod
    def _vote(votes, albums, mbid, count, score):
        for album in albums:
            had, best = votes.setdefault(album, {}).get(mbid, (0, score))
            votes[album][mbid] = (had + count, min(best, score))

    def _read(self, wanted_artists, wanted_releases):
        """The answers from one pass over the CSV."""
        artists = {}
        votes = {}
        self.status.update(force=True, step="reading", part=0.0, source=self.name)
        for credit, mbids, release, title, score in self._rows(lambda part: self.status.update(part=part)):
            credit = credit.casefold()
            if credit in wanted_artists:
                ids = _mbids(mbids)
                if len(ids) == 1:
                    artists.setdefault(credit, set()).add(ids[0])
            albums = wanted_releases.get((title.casefold(), credit))
            if albums:
                self._vote(votes, albums, release, 1, score)
        return artists, votes

    def _ask(self, index, wanted_artists, wanted_releases):
        """The answers from the index."""
        artists = {}
        votes = {}
        for name in wanted_artists:
            ids = {mbid for (mbid,) in index.execute("SELECT mbid FROM artists WHERE name = ? LIMIT 2", (name,))}
            if ids:
                artists[name] = ids
        for (title, credit), albums in wanted_releases.items():
            for release, count, score in index.execute(
                    "SELECT mbid, count, score FROM releases WHERE title = ? AND credit = ?", (title, credit)):
                self._vote(votes, albums, release, count, score)
        return artists, votes

    def _stamp(self):
        """What the index has to say to be of this CSV."""
        info = os.stat(self.path)
        return "{}:{}:{}".format(INDEX_VERSION, info.st_size, info.st_mtime_ns)

    def _index(self):
        """A connection to an index of the CSV, written first when there is
        none or it is of another CSV; None when there can be none."""
        if sqlite3 is None:
            return None
        stamp = self._stamp()
        try:
            index = sqlite3.connect("file:{}?mode=ro".format(urllib.parse.quote(self.index_path)), uri=True)
            try:
                (found,) = index.execute("SELECT value FROM meta WHERE key = 'stamp'").fetchone()
                if found == stamp:
                    return index
            except (sqlite3.Error, TypeError):
                pass
            index.close()
        except sqlite3.Error:
            pass
        try:
            self._write_index(stamp)
            return sqlite3.connect("file:{}?mode=ro".format(urllib.parse.quote(self.index_path)), uri=True)
        except (OSError, sqlite3.Error) as error:
            log.warning("The canonical data cannot be indexed (%s); reading it whole", error)
            return None

    def _write_index(self, stamp):
        message = "Indexing the canonical data, once for this dump"
        log.info(message)
        print(message, flush=True)
        began = time.monotonic()
        partial = self.index_path + ".partial"
        if os.path.exists(partial):
            os.remove(partial)
        index = sqlite3.connect(partial)
        try:
            index.executescript("""
                PRAGMA journal_mode = OFF;
                PRAGMA synchronous = OFF;
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE artists (name TEXT, mbid TEXT, PRIMARY KEY (name, mbid)) WITHOUT ROWID;
                CREATE TABLE releases (title TEXT, credit TEXT, mbid TEXT, count INTEGER, score INTEGER,
                                       PRIMARY KEY (title, credit, mbid)) WITHOUT ROWID;
            """)
            artists = []
            releases = []
            last_artist = last_release = None
            rows = 0

            def flush():
                index.executemany("INSERT OR IGNORE INTO artists VALUES (?, ?)", artists)
                index.executemany(
                    "INSERT INTO releases VALUES (?, ?, ?, ?, ?) ON CONFLICT (title, credit, mbid) "
                    "DO UPDATE SET count = count + excluded.count, score = min(score, excluded.score)",
                    releases)
                artists.clear()
                releases.clear()

            self.status.update(force=True, step="indexing", part=0.0, source=self.name)
            for credit, mbids, release, title, score in self._rows(lambda part: self.status.update(part=part)):
                rows += 1
                credit = credit.casefold()
                ids = _mbids(mbids)
                # the rows of a release mostly come together: count them here
                if len(ids) == 1 and (credit, ids[0]) != last_artist:
                    last_artist = (credit, ids[0])
                    artists.append(last_artist)
                key = (title.casefold(), credit, release)
                if releases and key == last_release:
                    entry = releases[-1]
                    releases[-1] = (entry[0], entry[1], entry[2], entry[3] + 1, min(entry[4], score))
                else:
                    last_release = key
                    releases.append(key + (1, score))
                if len(releases) >= 50000:
                    flush()
            flush()
            index.execute("INSERT INTO meta VALUES ('stamp', ?)", (stamp,))
            index.commit()
        finally:
            index.close()
        os.replace(partial, self.index_path)
        message = "Indexed {} rows of the canonical data in {}".format(rows, duration_text(time.monotonic() - began))
        log.info(message)
        print(message, flush=True)

    def _check(self):
        if self.error:
            raise LookupUnavailable(self.error)

    def artist(self, name, recordings=(), key=None):
        self._check()
        return self.artists.get(name.casefold())

    def release(self, credit, title, recordings=(), key=None):
        self._check()
        return self.releases.get(key)


class Status:
    """What the lookup does, for a caller to show. Each change goes to the
    listener, with force when it should be shown at once.

    step is indexing (writing the index of the canonical data), reading
    (reading the canonical data whole) or searching (asking the sources
    about each artist and album); part is how much of the step is done,
    from 0 to 1."""

    def __init__(self, listener=None):
        self.listener = listener or (lambda status, force: None)
        self.step = "searching"
        self.part = 0.0
        self.source = None
        self.done = 0
        self.total = 0
        self.found = 0
        self.current = None
        self.unavailable = []

    def update(self, force=False, **changes):
        for name, value in changes.items():
            setattr(self, name, value)
        self.listener(self, force)

    def as_dict(self):
        shown = {"step": self.step, "done": self.done, "total": self.total, "found": self.found}
        if self.source:
            shown["source"] = self.source
        if self.current:
            shown["current"] = self.current
        if self.unavailable:
            shown["unavailable"] = list(self.unavailable)
        return shown


class Sources:
    """Sources asked in turn. One that fails is left out from then on."""

    def __init__(self, sources):
        self.sources = list(sources)
        self.down = set()
        self.status = Status()

    @property
    def names(self):
        return [source.name for source in self.sources]

    @property
    def refreshed(self):
        """When the local data last changed, in ms: a miss checked before
        that is searched again."""
        return max([getattr(source, "modified", 0) for source in self.sources] or [0])

    def prepare(self, todo):
        for source in self.sources:
            if hasattr(source, "prepare"):
                source.prepare(todo, self.status)

    def find(self, kind, entry, recordings, key=None):
        """(mbid, source name, whether every source answered). Raises
        LookupUnavailable when no source can be used."""
        complete = True
        for source in self.sources:
            if source in self.down:
                complete = False
                continue
            if source.name != self.status.source:
                self.status.update(source=source.name)
            try:
                if isinstance(source, Canonical):
                    mbid = (source.artist(entry["name"], key=key) if kind == "artists"
                            else source.release(entry["credit"], entry["title"], key=key))
                elif kind == "artists":
                    mbid = source.artist(entry["name"], recordings)
                else:
                    mbid = source.release(entry["credit"], entry["title"], recordings)
            except LookupUnavailable as error:
                self.down.add(source)
                complete = False
                self.status.update(force=True, unavailable=[s.name for s in self.sources if s in self.down])
                if len(self.down) == len(self.sources):
                    raise
                message = "{}; looking up without it until the next scan".format(error)
                log.warning(message)
                print(message)
                continue
            if mbid:
                return mbid, source.name, complete
        if len(self.down) == len(self.sources):
            raise LookupUnavailable("no source can be used")
        return None, None, complete


# the web services by the name --skip gives them, in the order they are asked
WEB_SERVICES = ("listenbrainz", "musicbrainz", "lastfm")


def configured(version, canonical=None, environ=None, skip=(), **options):
    """The sources, in the order they are asked: the canonical data dump
    when the folder canonical holds one, then the web services the
    environment allows: ListenBrainz with LISTENBRAINZ_TOKEN, MusicBrainz,
    then Last.fm with LASTFM_API_KEY. A web service named in skip (see
    WEB_SERVICES) is not asked. options go to the web services."""
    skip = set(skip)
    unknown = skip - set(WEB_SERVICES)
    if unknown:
        raise ValueError("unknown web service: {}".format(", ".join(sorted(unknown))))
    path = find_canonical(canonical)
    sources = [Canonical(path)] if path else []
    environ = os.environ if environ is None else environ
    token = (environ.get("LISTENBRAINZ_TOKEN") or "").strip()
    if token and "listenbrainz" not in skip:
        sources.append(ListenBrainz(version, token, **options))
    if "musicbrainz" not in skip:
        sources.append(MusicBrainz(version, **options))
    api_key = (environ.get("LASTFM_API_KEY") or "").strip()
    if api_key and "lastfm" not in skip:
        sources.append(LastFm(version, api_key, **options))
    return Sources(sources)


def _due(entry, now, refreshed=0, names=None):
    """Whether a key is to be searched: never searched, not found more than
    MISS_RETRY_DAYS ago, not found before the local data last changed, or
    not found without asking one of the sources names (a miss an earlier
    scanner stored does not say which it asked: it is searched again once)."""
    if not entry:
        return True
    if entry.get("mbid"):
        return False
    checked = entry.get("checked") or 0
    if names is not None and set(names) - set(entry.get("sources") or []):
        return True
    return now - checked > MISS_RETRY_DAYS * DAY_MS or checked < refreshed


def candidates(document, lookups, now, refreshed=0, names=None):
    """The artists and albums to search for: (kind, key, entry). With names,
    the sources there are: a miss is searched again when one of them was
    not asked."""
    found = []
    for key, artist in document["artists"].items():
        if not artist.get("mbid") and _due(lookups["artists"].get(key), now, refreshed, names):
            found.append(("artists", key, artist))
    for key, album in document["albums"].items():
        if (not album.get("mbid") and album.get("title") and album.get("credit") and not is_year_edition(key, album)
                and _due(lookups["albums"].get(key), now, refreshed, names)):
            found.append(("albums", key, album))
    return found


def _tracks(album):
    """(artist credit, title, album title) of each titled track of an album."""
    return [
        (track.get("credit") or album.get("credit"), track["title"], album.get("title") or "")
        for track in album.get("tracks") or []
        if track.get("title") and (track.get("credit") or album.get("credit"))
    ]


def recordings_by_artist(document):
    """The tracks of each artist credit, by its casefolded name."""
    found = {}
    for album in document["albums"].values():
        for track in _tracks(album):
            found.setdefault(track[0].casefold(), []).append(track)
    return found


def run(document, lookups, sources, now, progress=lambda done, total: None, status=None):
    """Searches for what has no ID, storing each answer in lookups and in
    the document as it comes. A miss is stored only when every source
    answered, so a source that was left out is asked again at the next scan.
    status, when given, is told what the lookup does as it goes. Returns the
    number found; raises LookupUnavailable when no source can be used,
    keeping what was found until then."""
    if not isinstance(sources, Sources):
        sources = Sources([sources])
    if status is not None:
        sources.status = status
    status = sources.status
    todo = candidates(document, lookups, now, sources.refreshed, sources.names)
    if todo:
        sources.prepare(todo)
    by_artist = recordings_by_artist(document) if todo else {}
    found = 0
    began = time.monotonic()
    status.update(force=True, step="searching", part=0.0, done=0, total=len(todo), found=0)
    for done, (kind, key, entry) in enumerate(todo, start=1):
        if kind == "artists":
            recordings = by_artist.get(entry["name"].casefold(), [])
            current = entry["name"]
        else:
            recordings = _tracks(entry)
            current = "{} \u2013 {}".format(entry["credit"], entry["title"])
        status.update(current=current)
        mbid, source, complete = sources.find(kind, entry, recordings, key)
        if mbid:
            lookups[kind][key] = {"mbid": mbid, "checked": now, "source": source}
        elif complete:
            lookups[kind][key] = {"mbid": None, "checked": now, "sources": sources.names}
        log.debug(
            "%s %d of %d, %s: %s; about %s left",
            "Artist" if kind == "artists" else "Album",
            done, len(todo), current,
            "{} (from {})".format(mbid, source) if mbid else ("not found" if complete else "not found yet"),
            time_left(time.monotonic() - began, done, len(todo)),
        )
        if mbid:
            entry["mbid"] = mbid
            found += 1
        status.update(done=done, found=found, part=done / len(todo))
        progress(done, len(todo))
    status.update(force=True, current=None)
    return found
