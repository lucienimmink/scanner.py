# -*- coding: utf8 -*-
"""Builds the collection in format 2 from the scanned tracks.

Albums hold their tracks; artists are a map of their own that albums and
tracks point to by key, as an album can have several artists and an artist
can be on albums of others. See fileformat-plan.md.
"""

import posixpath
import re

from scanner._utils import short_hash

FORMAT_VERSION = 2
VARIOUS_ARTISTS = "Various Artists"
# MusicBrainz' own entry for compilations of several artists
VARIOUS_ARTISTS_MBID = "89ad4ac3-39f7-470e-963a-56509c546377"
DISC_FOLDER = re.compile(r"^(cd|disc|disk)\s*\d+$", re.IGNORECASE)

# fields of a track as format 2 writes them, in this order
TRACK_FIELDS = (
    "id", "disc", "number", "title", "credit", "artists", "file", "start",
    "end", "duration", "trackgain", "type", "samplerate", "bits_per_sample",
    "channels", "bitrate", "mbid",
)


def artist_key(name, mbid=None):
    """An artist's key: from the name, so a MusicBrainz ID found later does
    not change it; with the ID only to tell apart two artists of one name."""
    text = name.casefold() + ("|" + mbid if mbid else "")
    return short_hash("artist|" + text)


def album_key(albumartist, title, folder=None):
    """An album's key: album artist and title, or the folder and title for an
    album without album artist."""
    if folder is not None:
        return short_hash("album-folder|" + folder + "|" + (title or "").casefold())
    return short_hash("album|" + albumartist.casefold() + "|" + (title or "").casefold())


def edition_key(albumartist, title, edition):
    """The key of another edition of an album that has album_key(); edition is
    its MusicBrainz ID, or year_edition() without one."""
    return short_hash("album-edition|" + (albumartist or "").casefold() + "|" + (title or "").casefold() + "|" + edition)


def year_edition(year):
    return "year:" + str(year)[:4]


def is_year_edition(key, album):
    """Whether an album of the collection is told from another of its name by
    its year alone, so that a search by name finds the ID of either one."""
    return bool(album.get("year")) and key == edition_key(
        album.get("credit"), album.get("title"), year_edition(album["year"]))


def relative(path):
    """A track's path as format 2 writes it: `/`, no leading slash."""
    return (path or "").replace("\\", "/").lstrip("/")


def album_folder(folder):
    """The folder an album is grouped by: a disc folder (CD1, Disc 2)
    counts as the folder it is in."""
    if DISC_FOLDER.match(posixpath.basename(folder)):
        return posixpath.dirname(folder)
    return folder


def _year(value):
    if value in (None, "", 0, "0"):
        return None
    return str(value)


def _known(value):
    return value is not None and value != "" and value != []


class _Artists:
    """The artists of the collection, by key."""

    def __init__(self):
        self.entries = {}
        self.first_mbid = {}

    def add(self, name, mbid=None):
        folded = name.casefold()
        known = self.first_mbid.setdefault(folded, mbid)
        if known is None and mbid:
            self.first_mbid[folded] = known = mbid
        key = artist_key(name, mbid if mbid and mbid != known else None)
        entry = self.entries.setdefault(key, {"name": name})
        if mbid and not entry.get("mbid"):
            entry["mbid"] = mbid
        return key

    def credit(self, credit, names, mbids):
        """The keys of the artists of a credit: each name, with its ID when
        the IDs run parallel to the names. Without names, the credit is one
        artist: "A & B" is never split."""
        names = [name for name in names or [] if name] or ([credit] if credit else [])
        mbids = mbids if mbids and len(mbids) == len(names) else [None] * len(names)
        return [self.add(name, mbid) for name, mbid in zip(names, mbids)]


def _tidy(track):
    """The track with the names it is grouped by without spaces around them:
    " Opeth" and "Opeth" are one artist. Done here and not as a file is read,
    so it also holds for folders that did not change, and track IDs, which
    are made of the tags as they are, stay the same."""
    def strip(value):
        if isinstance(value, list):
            return [strip(name) for name in value]
        return value.strip() or None if isinstance(value, str) else value

    fields = ("artist", "albumartist", "album", "artists", "albumartists")
    names = {key: strip(track[key]) for key in fields if key in track}
    return {**track, **names}


def _group(folders):
    """The tracks of each album: (key, album artist credit or None, folder
    for grouping or None, title) -> tracks with their folder."""
    by_folder_title = {}
    for folder, entry in folders.items():
        for track in map(_tidy, entry["tracks"]):
            group = album_folder(posixpath.dirname(relative(track.get("path"))))
            by_folder_title.setdefault((group, track.get("album")), []).append((folder, track))
    albums = {}
    for (group, title), tracks in by_folder_title.items():
        if title is None:
            # no album tag: one album per folder
            credits = {(t.get("albumartist") or t.get("artist") or "").casefold() for _, t in tracks}
            various = len(credits) > 1
            first = tracks[0][1]
            credit = VARIOUS_ARTISTS if various else (first.get("albumartist") or first.get("artist") or None)
            albums[album_key(None, None, folder=group)] = {
                "credit": credit, "title": None, "tracks": list(tracks), "various": various,
            }
            continue
        with_artist = [(f, t) for f, t in tracks if t.get("albumartist")]
        without = [(f, t) for f, t in tracks if not t.get("albumartist")]
        for folder, track in with_artist:
            credit = track["albumartist"]
            key = album_key(credit, title)
            albums.setdefault(key, {"credit": credit, "title": title, "tracks": []})["tracks"].append((folder, track))
        if not without:
            continue
        performers = {(t.get("artist") or "").casefold() for _, t in without}
        compilation = any(t.get("compilation") for _, t in without)
        if len(performers) == 1 and not compilation:
            # one artist, no album artist tag: the artist is the album artist
            credit = without[0][1].get("artist") or None
            key = album_key(credit or "", title)
            albums.setdefault(key, {"credit": credit, "title": title, "tracks": []})["tracks"].extend(without)
        else:
            various = len(performers) > 1 or compilation
            key = album_key(None, title, folder=group)
            credit = VARIOUS_ARTISTS if various else (without[0][1].get("artist") or None)
            albums.setdefault(key, {"credit": credit, "title": title, "tracks": [], "various": various})["tracks"].extend(without)
    return _split_editions(albums)


class _Edition:
    """The tracks of one edition of an album, from one or more folders."""

    def __init__(self, tracks):
        self.tracks = tracks
        self.ids = {t["albummbid"] for _, t in tracks if t.get("albummbid")}
        self.years = {year[:4] for _, t in tracks if (year := _year(t.get("year")))}
        self.places = {(t.get("disc") or 1, t.get("number")) for _, t in tracks if t.get("number") is not None}

    def add(self, other):
        self.tracks = self.tracks + other.tracks
        self.ids |= other.ids
        self.years |= other.years
        self.places |= other.places

    @property
    def age(self):
        return min(self.years, default="9999"), min(self.ids, default="")

    @property
    def name(self):
        return min(self.ids) if self.ids else year_edition(min(self.years))

    def is_other_year(self, other):
        """Whether both are of one year, not the same one, and have a track
        in the same place: the discs of one album have not."""
        return (len(self.years) == len(other.years) == 1 and self.years != other.years
                and bool(self.places & other.places))


def _editions(tracks):
    """The editions of an album, the oldest first: the original. They are in
    folders of their own and have other MusicBrainz release IDs in their tags.
    Either one alone also tells discs of one album, or a tagging mistake. A
    folder without an ID is an edition when its year says so, and else belongs
    to the edition of its year, or to the original."""
    by_folder = {}
    for folder, track in tracks:
        group = album_folder(posixpath.dirname(relative(track.get("path"))))
        by_folder.setdefault(group, []).append((folder, track))
    found = [_Edition(by_folder[group]) for group in sorted(by_folder)]
    editions = []
    for edition in (e for e in found if e.ids):
        for same in [e for e in editions if e.ids & edition.ids]:
            editions.remove(same)
            edition.add(same)
        editions.append(edition)
    for edition in sorted((e for e in found if not e.ids), key=lambda e: e.age):
        editions.sort(key=lambda e: e.age)
        fitting = [e for e in editions if not edition.is_other_year(e)]
        if fitting:
            next((e for e in fitting if e.years == edition.years), fitting[0]).add(edition)
        else:
            editions.append(edition)
    return sorted(editions, key=lambda e: e.age)


def _split_editions(albums):
    """The albums, with each other edition under a key of its own. The original
    keeps its key and track IDs, so playlists and links to it stay right. So does
    a track of another edition, unless an older one has a track with its ID."""
    split = {}
    for key, album in albums.items():
        original, *others = _editions(album["tracks"])
        if not others:
            split[key] = album
            continue
        split[key] = {**album, "tracks": original.tracks}
        taken = {track.get("id") for _, track in original.tracks}
        for edition in others:
            split[edition_key(album["credit"], album["title"], edition.name)] = {
                **album,
                "original": key,
                "tracks": [
                    (folder, {**track, "id": short_hash("edition|" + edition.name + "|" + str(track.get("id")))}
                     if track.get("id") in taken else track)
                    for folder, track in edition.tracks
                ],
            }
            taken.update(track.get("id") for _, track in edition.tracks)
    return split


def _sort_key(track):
    number = track.get("number")
    return (
        track.get("disc") or 1,
        number if number is not None else float("inf"),
        track.get("title") or "",
        track.get("start") or 0,
    )


def build(folders, lookups=None, generated=0):
    """The collection: folders maps a scanned folder to {"tracks", "added"};
    lookups holds the MusicBrainz IDs found by name, by artist and album key.
    Returns the document and the number of tracks that share an ID."""
    lookups = lookups or {}
    found_artists = lookups.get("artists", {})
    found_albums = lookups.get("albums", {})
    artists = _Artists()
    albums = {}
    seen_ids = set()
    duplicates = 0
    # by key, but another edition after its original: JSMusicDB gives the first
    # of two albums with one name the plain URL
    by_key = sorted(_group(folders).items(), key=lambda item: (item[1].get("original", item[0]), "original" in item[1], item[0]))
    for key, group in by_key:
        tracks = sorted((t for _, t in group["tracks"]), key=_sort_key)
        first = tracks[0]
        credit = group["credit"]
        if group.get("various"):
            album_artists = [artists.add(VARIOUS_ARTISTS, VARIOUS_ARTISTS_MBID)]
        elif first.get("albumartist"):
            album_artists = artists.credit(credit, first.get("albumartists"), first.get("albumartistmbids"))
        else:
            album_artists = artists.credit(credit, first.get("artists"), first.get("artistmbids"))
        paths = [relative(t.get("path")) for t in tracks]
        folder = posixpath.commonpath([posixpath.dirname(p) for p in paths]) if paths else ""
        album = {
            "title": group["title"],
            "year": next((_year(t.get("year")) for t in tracks if _year(t.get("year"))), None),
            "credit": credit,
            "artists": album_artists,
            "compilation": bool(group.get("various")) or any(t.get("compilation") for t in tracks),
            "mbid": next((t.get("albummbid") for t in tracks if t.get("albummbid")), None)
            or (found_albums.get(key) or {}).get("mbid"),
            "albumgain": next((t.get("albumgain") for t in tracks if t.get("albumgain") is not None), None),
            "folder": folder,
            "modified": max(folders[f]["added"] for f, _ in group["tracks"]),
            "tracks": [],
        }
        for track, path in zip(tracks, paths):
            track_artists = artists.credit(track.get("artist"), track.get("artists"), track.get("artistmbids"))
            track_id = track.get("id")
            if track_id in seen_ids:
                duplicates += 1
            seen_ids.add(track_id)
            entry = {
                "id": track_id,
                "disc": track.get("disc"),
                "number": track.get("number"),
                "title": track.get("title"),
                "credit": track.get("artist") if track.get("artist") != credit else None,
                "artists": track_artists if track_artists != album_artists else None,
                "file": posixpath.relpath(path, folder) if folder else path,
                "start": track.get("start"),
                "end": track.get("end"),
                "duration": round(track["duration"]) if track.get("duration") is not None else None,
                "trackgain": track.get("trackgain"),
                "type": track.get("type"),
                "samplerate": track.get("samplerate"),
                "bits_per_sample": track.get("bits_per_sample"),
                "channels": track.get("channels"),
                "bitrate": track.get("bitrate"),
                "mbid": track.get("trackmbid"),
            }
            album["tracks"].append({k: entry[k] for k in TRACK_FIELDS if _known(entry[k])})
        albums[key] = {k: v for k, v in album.items() if _known(v) or k in ("folder", "tracks")}
    for key, entry in artists.entries.items():
        if not entry.get("mbid"):
            mbid = (found_artists.get(key) or {}).get("mbid")
            if mbid:
                entry["mbid"] = mbid
    document = {
        "version": FORMAT_VERSION,
        "generated": generated,
        "artists": dict(sorted(artists.entries.items())),
        "albums": albums,
    }
    return document, duplicates


def coverage(document, lookups=None):
    """How many artists and albums have a MusicBrainz ID, and from where."""
    lookups = lookups or {}
    result = {}
    for kind in ("artists", "albums"):
        found = lookups.get(kind, {})
        entries = document[kind]
        with_id = [key for key, entry in entries.items() if entry.get("mbid")]
        from_lookup = [key for key in with_id if (found.get(key) or {}).get("mbid") == entries[key]["mbid"]]
        result[kind] = {
            "total": len(entries),
            "tags": len(with_id) - len(from_lookup),
            "lookup": len(from_lookup),
            "missing": len(entries) - len(with_id),
        }
    return result
