#!/usr/bin/env python
# -*- coding: utf8 -*-
import hashlib


def short_hash(text):
    """16 hex characters of the SHA-1 of text: 64 bits, so two of 100,000
    tracks share one with a chance of about 1 in 3.7 billion."""
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def duration_text(seconds):
    """A duration for people: "42 s", "12 min 30 s", "1 h 5 min"."""
    seconds = int(round(seconds))
    if seconds < 60:
        return "{} s".format(seconds)
    if seconds < 3600:
        return "{} min {} s".format(seconds // 60, seconds % 60)
    return "{} h {} min".format(seconds // 3600, seconds % 3600 // 60)


def time_left(elapsed, done, total):
    """The time the rest takes at the pace so far, as text."""
    if done <= 0 or elapsed <= 0:
        return "unknown"
    return duration_text(elapsed / done * (total - done))


def track_id(key):
    """The ID of a track: a short hash of the text format 2.x encoded in
    base64, so an old ID converts with short_hash(base64decode(old))."""
    return short_hash(key)



class Time:
    def ums(i, ignoreZero=True):
        i = float(i)
        hours = int(i / 3600)
        rest = i % 3600
        minutes = int(rest / 60)
        seconds = int(rest % 60)
        if hours < 10:
            hours = "0" + str(hours)
        if minutes < 10:
            minutes = "0" + str(minutes)
        if seconds < 10:
            seconds = "0" + str(seconds)
        if ignoreZero:
            if hours == "00":
                hours = ""
            else:
                hours = hours + ":"
        else:
            hours = hours + ":"
        return hours + str(minutes) + ":" + str(seconds)


def album_artist(mfile):
    """The album artist of Vorbis comments: foobar2000 writes ALBUM ARTIST,
    other taggers ALBUMARTIST. Both count, as foobar2000 reads them."""
    for key in ("albumartist", "album artist"):
        try:
            return mfile[key][0]
        except KeyError:
            continue
    return None


def track_number(value):
    """The track number of a tag such as "3", "3/12" or "3\\12"; None when
    the tag is missing or holds no number. A file split by a cue sheet
    often has none: the cue sheet numbers its tracks."""
    if value is None:
        return None
    text = str(value).replace("\\", "/").split("/")[0].strip()
    try:
        return int(text)
    except ValueError:
        return None


def first(mfile, key):
    """The first value of a tag, or None when the file does not have it."""
    try:
        return mfile[key][0]
    except (KeyError, IndexError):
        return None


class force_unicode:
    def force_unicode(bstr, encoding, fallback_encodings=None):
        # We got unicode, we give unicode
        return bstr
        if isinstance(bstr, unicode):
            return bstr

        if fallback_encodings is None:
            fallback_encodings = ['UTF-16', 'UTF-8', 'ISO-8859-1']

        encodings = [encoding] + fallback_encodings

        for enc in encodings:
            try:
                return bstr.decode(enc)
            except UnicodeDecodeError:
                pass
            except AttributeError:
                pass

        # Finally, force the unicode
        return bstr.decode(encoding, 'ignore')
