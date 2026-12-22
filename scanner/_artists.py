#!/usr/bin/env python
# -*- coding: utf8 -*-
"""Read every artist of a track, and their MusicBrainz IDs.

The plain artist and album artist tags hold one display name, such as
"Anneke van Giersbergen & Danny Cavanagh". Taggers like MusicBrainz Picard
also write each credited artist on its own (ARTISTS, ALBUMARTISTS) and the
MusicBrainz ID of each, in the same order. Those are read here, per format.
"""

MB_ARTIST_ID = "MusicBrainz Artist Id"
MB_ALBUMARTIST_ID = "MusicBrainz Album Artist Id"
MB_ALBUM_ID = "MusicBrainz Album Id"
MB_RELEASE_TRACK_ID = "MusicBrainz Release Track Id"


def _clean(values, split_ids=False):
    """Strip and drop empty values; IDs written as "id1/id2" are split."""
    result = []
    for value in values or []:
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
        value = str(value)
        parts = value.split("/") if split_ids else [value]
        for part in parts:
            part = part.strip()
            if part and part not in result:
                result.append(part)
    return result


def _fields(artist, albumartist, artists, albumartists, artist_ids,
            albumartist_ids, album_ids):
    artists = artists or ([artist] if artist else [])
    albumartists = albumartists or ([albumartist] if albumartist else [])
    # the collection lists artists by album artist, falling back to the
    # track artist: the artist ID follows the same rule
    ids = albumartist_ids if albumartist else artist_ids
    return {
        "artists": artists,
        "albumartists": albumartists,
        "artistmbids": artist_ids,
        "albumartistmbids": albumartist_ids,
        # one ID only: a collaboration has no single artist to look up
        "artistmbid": ids[0] if len(ids) == 1 else None,
        "albummbid": album_ids[0] if album_ids else None,
    }


def _extras(release_track_ids, compilation):
    """The MusicBrainz release track ID, which is unique per track of a
    release (the "MusicBrainz Track Id" tag is the recording, shared by every
    release it is on), and the compilation flag: TCMP, cpil or COMPILATION."""
    if not isinstance(compilation, (list, tuple)):
        compilation = [compilation]  # MP4 gives cpil as a bool
    flag = compilation[0] if compilation else None
    return {
        "trackmbid": release_track_ids[0] if release_track_ids else None,
        "compilation": flag is True or str(flag).strip() == "1",
    }


def from_vorbis(mfile, artist, albumartist):
    """FLAC and Ogg Vorbis: keys are case-insensitive, values are lists."""

    def values(key):
        try:
            return mfile[key]
        except KeyError:
            return []

    track_artists = _clean(values("artists"))
    if not track_artists and len(values("artist")) > 1:
        track_artists = _clean(values("artist"))
    album_artists = _clean(values("albumartists"))
    if not album_artists and len(values("albumartist")) > 1:
        album_artists = _clean(values("albumartist"))
    return _fields(
        artist,
        albumartist,
        track_artists,
        album_artists,
        _clean(values("musicbrainz_artistid"), True),
        _clean(values("musicbrainz_albumartistid"), True),
        _clean(values("musicbrainz_albumid"), True),
    ) | _extras(
        _clean(values("musicbrainz_releasetrackid"), True),
        values("compilation"),
    )


def from_id3(mfile, artist, albumartist):
    """MP3: multiple values sit in one frame; IDs may be joined by "/"."""

    def values(key):
        result = []
        for frame in mfile.tags.getall(key) if mfile.tags else []:
            result.extend(frame.text)
        return result

    def txxx(desc):
        # TXXX descriptions are matched without regard to case
        result = []
        for frame in mfile.tags.getall("TXXX") if mfile.tags else []:
            if frame.desc.casefold() == desc.casefold():
                result.extend(frame.text)
        return result

    track_artists = _clean(txxx("ARTISTS"))
    if not track_artists and len(values("TPE1")) > 1:
        track_artists = _clean(values("TPE1"))
    album_artists = _clean(txxx("ALBUMARTISTS"))
    if not album_artists and len(values("TPE2")) > 1:
        album_artists = _clean(values("TPE2"))
    return _fields(
        artist,
        albumartist,
        track_artists,
        album_artists,
        _clean(txxx(MB_ARTIST_ID), True),
        _clean(txxx(MB_ALBUMARTIST_ID), True),
        _clean(txxx(MB_ALBUM_ID), True),
    ) | _extras(_clean(txxx(MB_RELEASE_TRACK_ID), True), values("TCMP"))


def from_mp4(mfile, artist, albumartist):
    """M4A: Picard writes freeform iTunes atoms holding bytes."""

    def values(key):
        try:
            return mfile[key]
        except KeyError:
            return []

    def freeform(name):
        return values("----:com.apple.iTunes:" + name)

    track_artists = _clean(freeform("ARTISTS"))
    if not track_artists and len(values("\xa9ART")) > 1:
        track_artists = _clean(values("\xa9ART"))
    album_artists = _clean(freeform("ALBUMARTISTS"))
    if not album_artists and len(values("aART")) > 1:
        album_artists = _clean(values("aART"))
    return _fields(
        artist,
        albumartist,
        track_artists,
        album_artists,
        _clean(freeform(MB_ARTIST_ID), True),
        _clean(freeform(MB_ALBUMARTIST_ID), True),
        _clean(freeform(MB_ALBUM_ID), True),
    ) | _extras(_clean(freeform(MB_RELEASE_TRACK_ID), True), values("cpil"))
