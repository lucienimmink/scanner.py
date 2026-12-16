#!/usr/bin/env python
# -*- coding: utf8 -*-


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
