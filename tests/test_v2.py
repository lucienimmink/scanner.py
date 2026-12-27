import base64
import contextlib
import io
import json
import logging
import os
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mutagen.flac import FLAC
from mutagen.id3 import ID3, TALB, TCMP, TIT2, TPE1, TXXX

import scanner.library as library
import scanner.lookup as lookup
import scanner.state as state_store
from scanner._utils import short_hash, track_id
from tests.test_cue import read_collection, scanner_cli, write_flac
from tests.test_replaygain import FRAME


def quiet(function, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return function(*args, **kwargs)


class Library(unittest.TestCase):
    """How format 2 groups tracks into albums and artists."""

    def build(self, tracks):
        folders = {}
        for track in tracks:
            folder = os.path.dirname(track["path"]).lstrip("/")
            folders.setdefault(folder, {"tracks": [], "added": 1})["tracks"].append(track)
        document, _duplicates = library.build(folders)
        return document

    def track(self, path, **fields):
        return dict({"path": "/" + path, "id": short_hash(path), "type": "flac", "duration": 1000}, **fields)

    def test_a_collab_links_each_artist_and_keeps_the_credit(self):
        document = self.build([
            self.track("Duo/01.flac", title="X", album="In Parallel", artist="A & B", albumartist="A & B",
                       artists=["A", "B"], albumartists=["A", "B"], albumartistmbids=["id-a", "id-b"]),
        ])
        (album,) = document["albums"].values()
        self.assertEqual(album["credit"], "A & B")
        self.assertEqual([document["artists"][key]["name"] for key in album["artists"]], ["A", "B"])
        self.assertEqual([document["artists"][key]["mbid"] for key in album["artists"]], ["id-a", "id-b"])
        # the same credit as the album: not repeated on the track
        self.assertNotIn("credit", album["tracks"][0])
        self.assertNotIn("artists", album["tracks"][0])

    def test_spaces_around_a_name_make_no_other_artist_or_album(self):
        tracks = [
            self.track("C/01.flac", title="A", album="Live", artist=" Celldweller", artists=[" Celldweller"]),
            self.track("C/02.flac", title="B", album="Live ", artist="Celldweller", artists=["Celldweller"]),
            self.track("G/01.flac", title="C", album="Opus", artist="Ghost", albumartist="Ghost "),
            self.track("G/02.flac", title="D", album="Opus", artist="Ghost", albumartist="Ghost"),
        ]
        document = self.build(tracks)
        self.assertEqual(sorted(a["name"] for a in document["artists"].values()), ["Celldweller", "Ghost"])
        self.assertEqual(sorted((a["title"], a["credit"], len(a["tracks"])) for a in document["albums"].values()),
                         [("Live", "Celldweller", 2), ("Opus", "Ghost", 2)])
        # the tracks keep their IDs, and what was read stays as it was
        ids = {t["id"] for a in document["albums"].values() for t in a["tracks"]}
        self.assertEqual(ids, {t["id"] for t in tracks})
        self.assertEqual(tracks[0]["artist"], " Celldweller")

    def test_a_name_of_only_spaces_is_no_name(self):
        document = self.build([self.track("S/01.flac", title="A", album=" ", artist="Opeth", albumartist="  ")])
        (album,) = document["albums"].values()
        self.assertNotIn("title", album)
        self.assertEqual([a["name"] for a in document["artists"].values()], ["Opeth"])

    def test_a_credit_without_artist_tags_is_one_artist(self):
        document = self.build([self.track("S/01.flac", title="X", album="Y", artist="Simon & Garfunkel")])
        self.assertEqual([a["name"] for a in document["artists"].values()], ["Simon & Garfunkel"])

    def test_a_various_artists_album_without_album_artist_stays_one_album(self):
        document = self.build([
            self.track("Comp/CD1/01.flac", title="One", album="Comp", artist="Ayreon", disc=1, number=1),
            self.track("Comp/CD2/01.flac", title="Two", album="Comp", artist="Opeth", disc=2, number=1),
        ])
        (album,) = document["albums"].values()
        self.assertEqual(album["credit"], "Various Artists")
        self.assertTrue(album["compilation"])
        self.assertEqual(album["folder"], "Comp")
        self.assertEqual([t["file"] for t in album["tracks"]], ["CD1/01.flac", "CD2/01.flac"])
        self.assertEqual([t["credit"] for t in album["tracks"]], ["Ayreon", "Opeth"])
        various = document["artists"][album["artists"][0]]
        self.assertEqual(various["mbid"], library.VARIOUS_ARTISTS_MBID)

    def test_the_compilation_flag_makes_a_various_artists_album(self):
        document = self.build([self.track("C/01.flac", title="X", album="Hits", artist="Opeth", compilation=True)])
        (album,) = document["albums"].values()
        self.assertEqual(album["credit"], "Various Artists")

    def test_one_artist_without_album_artist_is_the_album_artist(self):
        document = self.build([
            self.track("O/01.flac", title="A", album="Damnation", artist="Opeth", number=2),
            self.track("O/02.flac", title="B", album="Damnation", artist="Opeth", number=1),
        ])
        (album,) = document["albums"].values()
        self.assertEqual(album["credit"], "Opeth")
        self.assertFalse(album["compilation"])
        self.assertEqual([t["title"] for t in album["tracks"]], ["B", "A"])

    def test_one_album_artist_in_two_folders_is_one_album(self):
        document = self.build([
            self.track("a/01.flac", title="A", album="X", albumartist="Opeth"),
            self.track("b/01.flac", title="B", album="X", albumartist="Opeth"),
        ])
        self.assertEqual(len(document["albums"]), 1)

    def edition(self, folder, mbid, year, titles=("A", "B"), **fields):
        """The tracks of an edition, with the IDs their tags give them."""
        return [self.track("{}/{:02}.flac".format(folder, number), id=short_hash(title), number=number, title=title,
                           album="Equation", artist="Ayreon", year=year, albummbid=mbid, **fields)
                for number, title in enumerate(titles, 1)]

    def test_editions_in_their_own_folders_are_albums_of_their_own(self):
        original = self.edition("Equation", "id-z", "2004")
        remix = self.edition("Equation 2025", "id-a", "2025-04-18", ("A", "B", "Bonus"), albumartist="Ayreon")
        document = self.build(remix + original)
        albums = sorted(document["albums"].items(), key=lambda item: item[1]["year"])
        self.assertEqual([(a["title"], a["year"], a["mbid"], a["folder"], len(a["tracks"])) for _, a in albums],
                         [("Equation", "2004", "id-z", "Equation", 2),
                          ("Equation", "2025-04-18", "id-a", "Equation 2025", 3)])
        # the original keeps its key and track IDs, the other shares none, and
        # keeps that of a track only it has
        self.assertEqual(albums[1][1]["tracks"][2]["id"], short_hash("Bonus"))
        self.assertEqual(albums[0][0], library.album_key("Ayreon", "Equation"))
        self.assertEqual([t["id"] for t in albums[0][1]["tracks"]], [t["id"] for t in original])
        self.assertEqual(len({t["id"] for _, a in albums for t in a["tracks"]}), 5)
        # and it comes first in the file, whatever the hashes are
        self.assertEqual([a["year"] for a in document["albums"].values()], ["2004", "2025-04-18"])
        # the same whatever order the folders come in
        self.assertEqual(self.build(original + remix)["albums"], document["albums"])

    def test_a_newer_edition_leaves_the_others_as_they_were(self):
        editions = self.edition("E1", "id-a", "2004") + self.edition("E2", "id-b", "2025")
        with_third = self.build(editions + self.edition("E3", "id-c", "2030"))["albums"]
        for key, album in self.build(editions)["albums"].items():
            self.assertEqual(with_third[key], album)

    def test_the_original_comes_first_for_any_name_of_the_ids(self):
        for number in range(20):
            document = self.build(self.edition("E2", "id-{}".format(number), "2025") + self.edition("E1", "id-x", "2004"))
            self.assertEqual([a["year"] for a in document["albums"].values()], ["2004", "2025"])

    def test_folders_of_one_release_are_one_album(self):
        for first, second in (("id-a", "id-a"), (None, None), ("id-a", None)):
            document = self.build(self.edition("Wall - Disc 1", first, "1979", disc=1)
                                  + self.edition("Wall - Disc 2", second, "1979", ("C", "D"), disc=2))
            (album,) = document["albums"].values()
            self.assertEqual(len(album["tracks"]), 4)

    def test_two_release_ids_in_one_folder_are_one_album(self):
        for folders in (("19", "19"), ("19/CD1", "19/CD2")):
            document = self.build(self.edition(folders[0], "id-a", "2008")
                                  + self.edition(folders[1], "id-b", "2008", ("C", "D")))
            self.assertEqual(len(document["albums"]), 1)

    def test_folders_joined_by_an_id_or_without_one(self):
        document = self.build(
            self.edition("A", "id-a", "2004") + self.edition("B", "id-b", "2025", ("C",))
            + self.edition("C", "id-a", "2004", ("D",)) + self.edition("D", None, None, ("E",)))
        self.assertEqual([(a["year"], len(a["tracks"])) for a in document["albums"].values()], [("2004", 4), ("2025", 1)])

    def test_two_albums_of_one_name_without_ids_are_told_apart_by_their_year(self):
        # one of them without disc numbers, as in Stone Temple Pilots (2018)
        older = self.edition("STP 2010", None, "2010", disc=1)
        newer = self.edition("STP 2018", None, "2018-03-16", ("C", "D"))
        document = self.build(newer + older)
        self.assertEqual([(a["year"], a["folder"]) for a in document["albums"].values()],
                         [("2010", "STP 2010"), ("2018-03-16", "STP 2018")])
        first, second = document["albums"].items()
        self.assertEqual(first[0], library.album_key("Ayreon", "Equation"))
        self.assertEqual([t["id"] for t in first[1]["tracks"]], [t["id"] for t in older])
        self.assertEqual([t["id"] for t in second[1]["tracks"]], [t["id"] for t in newer])
        self.assertEqual([library.is_year_edition(*album) for album in (first, second)], [False, True])
        # also when only one has an ID
        for ids in (("id-a", None), (None, "id-a")):
            document = self.build(self.edition("E1", ids[0], "2010") + self.edition("E2", ids[1], "2018"))
            self.assertEqual(len(document["albums"]), 2)

    def test_a_year_alone_does_not_split_an_album(self):
        first = self.edition("Wall - Disc 1", None, "1979", disc=1)
        for second in (
            # its second disc, with the year of a reissue
            self.edition("Wall - Disc 2", None, "1980", ("C", "D"), disc=2),
            # the same year twice, or no year
            self.edition("Wall (Japan)", None, "1979", disc=1),
            self.edition("Wall (Japan)", None, None, disc=1),
        ):
            self.assertEqual(len(self.build(first + second)["albums"]), 1)
        # one folder
        self.assertEqual(len(self.build(first + self.edition("Wall - Disc 1", None, "1980", ("C", "D")))["albums"]), 1)

    def test_a_folder_without_id_joins_the_edition_of_its_year(self):
        document = self.build(
            self.edition("A", "id-a", "2004") + self.edition("B", "id-b", "2025")
            + self.edition("B bonus", None, "2025", ("C",), disc=2))
        self.assertEqual([(a["year"], len(a["tracks"])) for a in document["albums"].values()], [("2004", 2), ("2025", 3)])

    def test_an_album_told_apart_by_its_year_is_not_looked_up_by_name(self):
        document = self.build(self.edition("E1", None, "2010") + self.edition("E2", None, "2018"))
        empty = {"artists": {}, "albums": {}}
        self.assertEqual([entry["year"] for kind, _, entry in lookup.candidates(document, empty, 1) if kind == "albums"],
                         ["2010"])

    def test_tracks_without_album_make_an_album_per_folder(self):
        document = self.build([
            self.track("a/01.flac", title="A", artist="Opeth"),
            self.track("b/01.flac", title="B", artist="Opeth"),
        ])
        self.assertEqual(len(document["albums"]), 2)
        self.assertTrue(all("title" not in album for album in document["albums"].values()))

    def test_keys_come_from_names_not_from_ids(self):
        without = self.build([self.track("a/01.flac", title="A", album="X", artist="Opeth")])
        found = self.build([self.track("a/01.flac", title="A", album="X", artist="Opeth", artistmbids=["id"])])
        self.assertEqual(list(without["artists"]), list(found["artists"]))
        self.assertEqual(list(without["albums"]), list(found["albums"]))

    def test_two_artists_of_one_name_are_told_apart_by_their_ids(self):
        document = self.build([
            self.track("a/01.flac", title="A", album="X", artist="Nirvana", artistmbids=["us"]),
            self.track("b/01.flac", title="B", album="Y", artist="Nirvana", artistmbids=["uk"]),
        ])
        self.assertEqual(sorted(a["mbid"] for a in document["artists"].values()), ["uk", "us"])

    def test_empty_fields_are_left_out_and_durations_are_whole(self):
        document = self.build([self.track("a/01.flac", title="A", album="X", artist="O", duration=556493.33)])
        (album,) = document["albums"].values()
        self.assertNotIn("year", album)
        self.assertNotIn("trackgain", album["tracks"][0])
        self.assertEqual(album["tracks"][0]["duration"], 556493)


class TrackIds(unittest.TestCase):
    def test_an_old_id_converts_to_the_new_one(self):
        key = "OpethDamnation11Windowpane_flac"
        old = base64.b64encode(key.encode("utf-8")).decode()
        self.assertEqual(short_hash(base64.b64decode(old).decode("utf-8")), track_id(key))
        self.assertEqual(len(track_id(key)), 16)

    def test_a_track_without_tags_gets_an_id_from_its_path(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "music").mkdir()
            write_flac(Path(root) / "music" / "a.flac", 10, {})
            write_flac(Path(root) / "music" / "b.flac", 10, {})
            quiet(scanner_cli.scan, str(Path(root) / "music"), str(Path(root) / "out"), lookups=False)
            document = read_collection(Path(root) / "out")
            ids = [t["id"] for album in document["albums"].values() for t in album["tracks"]]
            self.assertEqual(len(set(ids)), 2)
            self.assertEqual(ids[0], short_hash("path|a.flac"))

    def test_the_scan_reports_tracks_that_share_an_id(self):
        folders = {"a": {"added": 1, "tracks": [
            {"path": "/a/1.flac", "id": "same", "title": "A", "album": "X", "artist": "O"},
            {"path": "/a/2.flac", "id": "same", "title": "A", "album": "X", "artist": "O"},
        ]}}
        _document, duplicates = library.build(folders)
        self.assertEqual(duplicates, 1)


class Tags(unittest.TestCase):
    def test_flac_gives_the_compilation_flag_and_release_track_id(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "a.flac"
            write_flac(path, 10, {"title": "A", "album": "X", "artist": "O", "compilation": "1",
                                  "musicbrainz_releasetrackid": "rt-1"})
            pattern, parser, module = scanner_cli.PARSERS[1]
            record = scanner_cli.parse_file(str(path), parser, module, root)
            self.assertTrue(record["compilation"])
            self.assertEqual(record["trackmbid"], "rt-1")

    def test_mp3_gives_the_compilation_flag_and_release_track_id(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "a.mp3"
            path.write_bytes(FRAME * 40)
            tags = ID3()
            tags.add(TPE1(encoding=3, text=["O"]))
            tags.add(TALB(encoding=3, text=["X"]))
            tags.add(TIT2(encoding=3, text=["A"]))
            tags.add(TCMP(encoding=3, text=["1"]))
            tags.add(TXXX(encoding=3, desc="MusicBrainz Release Track Id", text=["rt-2"]))
            tags.save(path)
            pattern, parser, module = scanner_cli.PARSERS[0]
            record = scanner_cli.parse_file(str(path), parser, module, root)
            self.assertTrue(record["compilation"])
            self.assertEqual(record["trackmbid"], "rt-2")

    def test_without_the_flag_a_track_is_no_compilation(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "a.flac"
            write_flac(path, 10, {"title": "A"})
            pattern, parser, module = scanner_cli.PARSERS[1]
            record = scanner_cli.parse_file(str(path), parser, module, root)
            self.assertFalse(record["compilation"])
            self.assertIsNone(record["trackmbid"])


class ScanFixture(unittest.TestCase):
    """A library to scan, counting the files each scan parses."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.music = self.root / "music"
        self.out = self.root / "out"
        self.parsed = []
        real = scanner_cli.parse_file

        def counting(filename, *args):
            self.parsed.append(Path(filename).relative_to(self.music).as_posix())
            return real(filename, *args)

        patcher = patch.object(scanner_cli, "parse_file", side_effect=counting)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.temp.cleanup()

    def album(self, folder, *titles):
        path = self.music / folder
        path.mkdir(parents=True, exist_ok=True)
        for number, title in enumerate(titles, start=1):
            write_flac(path / "{:02} {}.flac".format(number, title), 10,
                       {"title": title, "artist": "Opeth", "album": folder, "tracknumber": str(number)})
        return path

    def scan(self, **options):
        self.parsed = []
        quiet(scanner_cli.scan, str(self.music), str(self.out), lookups=False, **options)
        document = read_collection(self.out)
        return sorted(t["title"] for album in document["albums"].values() for t in album["tracks"])

    def age(self, path, seconds):
        stamp = time.time() - seconds
        os.utime(path, (stamp, stamp))

class Incremental(ScanFixture):
    def test_an_unchanged_library_parses_nothing(self):
        self.album("Damnation", "Windowpane")
        self.album("Deliverance", "Wreath")
        self.assertEqual(self.scan(), ["Windowpane", "Wreath"])
        self.assertEqual(len(self.parsed), 2)
        self.assertEqual(self.scan(), ["Windowpane", "Wreath"])
        self.assertEqual(self.parsed, [])

    def test_a_retagged_file_rescans_its_folder_only(self):
        damnation = self.album("Damnation", "Windowpane", "Death Whispered a Lullaby")
        self.album("Deliverance", "Wreath")
        for path in self.music.rglob("*.flac"):
            self.age(path, 100)
        self.scan()
        song = FLAC(damnation / "01 Windowpane.flac")
        song["title"] = "Windowpane (Remix)"
        song.save()
        self.assertIn("Windowpane (Remix)", self.scan())
        self.assertEqual(sorted(self.parsed), ["Damnation/01 Windowpane.flac", "Damnation/02 Death Whispered a Lullaby.flac"])

    def test_new_and_removed_folders(self):
        gone = self.album("Damnation", "Windowpane")
        self.album("Deliverance", "Wreath")
        self.scan()
        (gone / "01 Windowpane.flac").unlink()
        gone.rmdir()
        self.album("Ghost Reveries", "Ghost of Perdition")
        self.assertEqual(self.scan(), ["Ghost of Perdition", "Wreath"])
        self.assertEqual(self.parsed, ["Ghost Reveries/01 Ghost of Perdition.flac"])

    def test_full_parses_everything(self):
        self.album("Damnation", "Windowpane")
        self.scan()
        self.scan(full=True)
        self.assertEqual(self.parsed, ["Damnation/01 Windowpane.flac"])

    def test_fast_trusts_the_folder_time(self):
        damnation = self.album("Damnation", "Windowpane")
        self.age(damnation / "01 Windowpane.flac", 100)
        self.scan()
        song = FLAC(damnation / "01 Windowpane.flac")
        song["title"] = "Retagged"
        song.save()
        folder_time = int(os.stat(damnation).st_mtime)
        os.utime(damnation, (folder_time, folder_time))
        self.assertEqual(self.scan(fast=True), ["Windowpane"])
        self.assertEqual(self.parsed, [])
        self.assertEqual(self.scan(), ["Retagged"])

    def test_only_rescans_the_named_folders(self):
        self.album("Damnation", "Windowpane")
        self.album("Deliverance", "Wreath")
        self.scan()
        self.scan(only=["Damnation"])
        self.assertEqual(self.parsed, ["Damnation/01 Windowpane.flac"])

    def test_times_are_compared_in_whole_seconds(self):
        damnation = self.album("Damnation", "Windowpane")
        path = damnation / "01 Windowpane.flac"
        os.utime(path, ns=(1_700_000_000_123_456_789, 1_700_000_000_123_456_789))
        self.scan()
        # as the same file looks over SMB: the same second, less precise
        os.utime(path, ns=(1_700_000_000_100_000_000, 1_700_000_000_100_000_000))
        self.scan()
        self.assertEqual(self.parsed, [])

    def test_the_state_uses_relative_paths(self):
        self.album("Damnation", "Windowpane")
        self.scan()
        saved = state_store.load(str(self.out))
        self.assertEqual(list(saved["folders"]), ["Damnation"])
        self.assertEqual(saved["folders"]["Damnation"]["tracks"][0]["path"].lstrip("/\\"), "Damnation/01 Windowpane.flac".replace("/", os.sep))

    def test_an_album_keeps_the_time_it_was_first_seen(self):
        damnation = self.album("Damnation", "Windowpane")
        self.age(damnation, 3600)
        self.scan()
        first = next(iter(read_collection(self.out)["albums"].values()))["modified"]
        self.assertEqual(first, int(os.stat(damnation).st_mtime) * 1000)
        (damnation / "cover.jpg").write_bytes(b"")
        write_flac(damnation / "02 Weakness.flac", 10, {"title": "Weakness", "artist": "Opeth", "album": "Damnation"})
        self.scan()
        again = next(iter(read_collection(self.out)["albums"].values()))["modified"]
        self.assertEqual(again, first)

    def test_a_folder_added_later_is_new(self):
        self.album("Damnation", "Windowpane")
        self.scan()
        later = self.album("Deliverance", "Wreath")
        self.age(later, 10 ** 6)
        before = time.time() * 1000
        self.scan()
        albums = read_collection(self.out)["albums"].values()
        added = next(a["modified"] for a in albums if a.get("title") == "Deliverance")
        self.assertGreaterEqual(added, before - 1000)


class Resume(ScanFixture):
    """A stopped scan keeps the folders it parsed."""

    def stop_at(self, stop_name):
        real = scanner_cli.parse_file

        def parse(filename, *args):
            if Path(filename).parent.name == stop_name:
                raise KeyboardInterrupt
            return real(filename, *args)

        return patch.object(scanner_cli, "parse_file", side_effect=parse)

    def test_a_stopped_scan_resumes_where_it_was(self):
        self.album("A", "One")
        self.album("B", "Two")
        self.album("C", "Three")
        with self.stop_at("B"), self.assertRaises(KeyboardInterrupt):
            quiet(scanner_cli.scan, str(self.music), str(self.out), lookups=False)
        saved = state_store.load(str(self.out))
        self.assertEqual(list(saved["folders"]), ["A"])
        self.assertFalse((self.out / state_store.LOCK_FILE).exists())
        self.assertEqual(self.scan(), ["One", "Three", "Two"])
        self.assertEqual(sorted(self.parsed), ["B/01 Two.flac", "C/01 Three.flac"])

    def test_a_resumed_first_scan_dates_folders_by_their_time(self):
        self.album("A", "One")
        later = self.album("B", "Two")
        self.age(later, 10 ** 6)
        with self.stop_at("B"), self.assertRaises(KeyboardInterrupt):
            quiet(scanner_cli.scan, str(self.music), str(self.out), lookups=False)
        self.scan()
        albums = read_collection(self.out)["albums"].values()
        added = next(a["modified"] for a in albums if a.get("title") == "B")
        self.assertEqual(added, int(os.stat(later).st_mtime) * 1000)
        self.assertNotIn("initial", state_store.load(str(self.out)))

    def test_the_state_is_saved_while_parsing(self):
        self.album("A", "One")
        self.album("B", "Two")
        saves = []
        real = state_store.save
        with patch.object(scanner_cli, "SAVE_INTERVAL", 0), \
                patch.object(state_store, "save", side_effect=lambda *a: (saves.append(1), real(*a))):
            self.scan()
        # after each folder, and once when the scan is done
        self.assertEqual(len(saves), 3)

    def test_full_keeps_lookups_and_first_seen_times(self):
        self.album("A", "One")
        self.scan()
        saved = state_store.load(str(self.out))
        saved["folders"]["A"]["added"] = 12345
        saved["lookups"]["artists"]["somekey"] = {"mbid": "kept", "checked": 1}
        state_store.save(str(self.out), saved)
        self.scan(full=True)
        self.assertEqual(self.parsed, ["A/01 One.flac"])
        again = state_store.load(str(self.out))
        self.assertEqual(again["folders"]["A"]["added"], 12345)
        self.assertEqual(again["lookups"]["artists"]["somekey"]["mbid"], "kept")


class Locking(unittest.TestCase):
    def test_a_second_scan_waits_for_none_and_fails(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "music").mkdir()
            out = Path(root) / "out"
            out.mkdir()
            with state_store.Lock(str(out)):
                with self.assertRaises(state_store.LockError):
                    quiet(scanner_cli.scan, str(Path(root) / "music"), str(out), lookups=False)
            quiet(scanner_cli.scan, str(Path(root) / "music"), str(out), lookups=False)
            self.assertFalse((out / state_store.LOCK_FILE).exists())

    def test_the_lock_of_a_process_that_is_gone_is_stale(self):
        with tempfile.TemporaryDirectory() as out:
            with open(os.path.join(out, state_store.LOCK_FILE), "w", encoding="utf-8") as lock_file:
                json.dump({"host": socket.gethostname(), "pid": 2 ** 22 + 12345}, lock_file)
            with state_store.Lock(out):
                pass

    def test_the_command_line_reports_a_held_lock(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "music").mkdir()
            out = Path(root) / "out"
            out.mkdir()
            with state_store.Lock(str(out)), patch.object(scanner_cli.logging, "basicConfig"):
                code = quiet(scanner_cli.main, [str(Path(root) / "music"), "--destpath", str(out), "--no-lookup"])
            self.assertEqual(code, scanner_cli.EXIT_LOCKED)
            self.assertEqual(code, 75)


class Debug(unittest.TestCase):
    def test_debug_logs_each_step_to_stdout(self):
        with tempfile.TemporaryDirectory() as root:
            music = Path(root) / "music" / "Damnation"
            music.mkdir(parents=True)
            write_flac(music / "01.flac", 10, {"title": "W", "artist": "Opeth", "album": "Damnation"})
            output = io.StringIO()
            logger = scanner_cli.log
            self.addCleanup(lambda: (logger.handlers.clear(), logger.setLevel(logging.NOTSET)))
            with patch.object(scanner_cli.logging, "basicConfig"), patch.object(sys, "stdout", output):
                scanner_cli.main([str(Path(root) / "music"), "--destpath", str(Path(root) / "out"), "--no-lookup", "--debug"])
            text = output.getvalue()
            self.assertIn("Folder 'Damnation' is parsed: new folder", text)
            self.assertIn("Folder 1 of 1 'Damnation': 1 files, 1 tracks in ", text)
            self.assertIn("1 of 1 files done, about 0 s left", text)
            self.assertIn("node-music.v2.json (", text)

    def test_debug_lines_stay_out_of_the_log_file(self):
        with tempfile.TemporaryDirectory() as root:
            logfile = os.path.join(root, "scanner.log")
            root_logger = logging.getLogger()
            saved = (list(root_logger.handlers), root_logger.level)
            root_logger.handlers = []

            def restore():
                for handler in root_logger.handlers:
                    handler.close()
                root_logger.handlers, level = saved
                root_logger.setLevel(level)
                scanner_cli.log.handlers.clear()
                scanner_cli.log.setLevel(logging.NOTSET)

            self.addCleanup(restore)
            with patch.object(sys, "stdout", io.StringIO()) as output:
                scanner_cli.configure_logging(True, logfile)
                scanner_cli.log.debug("a step")
                logging.getLogger("scanner.lookup").debug("a request")
                logging.getLogger("scanner_cli").error("a broken file")
            with open(logfile, encoding="utf-8") as log_file:
                written = log_file.read()
            self.assertNotIn("a step", written)
            self.assertNotIn("a request", written)
            self.assertIn("a broken file", written)
            self.assertIn("a step", output.getvalue())
            self.assertIn("a request", output.getvalue())

    def test_without_debug_no_step_is_logged(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "music").mkdir()
            output = io.StringIO()
            self.addCleanup(lambda: scanner_cli.log.setLevel(logging.NOTSET))
            with patch.object(scanner_cli.logging, "basicConfig"), patch.object(sys, "stdout", output):
                scanner_cli.main([str(Path(root) / "music"), "--destpath", str(Path(root) / "out"), "--no-lookup"])
            self.assertNotIn("scanner Scanning", output.getvalue())


class ProgressFile(unittest.TestCase):
    def progress(self):
        self.now = 0.0
        self.file = io.StringIO()
        self.writes = []
        real_write = self.file.write
        self.file.write = lambda text: (self.writes.append(text), real_write(text))[1]
        return scanner_cli.Progress(self.file, clock=lambda: self.now)

    def test_whole_percentages_as_they_go_up_and_only_changes(self):
        progress = self.progress()
        for done in range(0, 1001):
            progress.update(done, 1000)
        self.assertEqual(self.writes, [str(n) for n in range(0, 101)])

    def test_a_fraction_at_least_every_10_seconds(self):
        progress = self.progress()
        progress.update(0, 100000)
        self.now = 9.0
        progress.update(300, 100000)
        self.assertEqual(self.file.getvalue(), "0")
        self.now = 10.0
        progress.update(371, 100000)
        self.assertEqual(self.file.getvalue(), "0.37")
        self.now = 15.0
        progress.update(600, 100000)
        self.assertEqual(self.file.getvalue(), "0.37")
        # the whole percentage once it goes up, never back to a lower value
        progress.update(1000, 100000)
        self.assertEqual(self.file.getvalue(), "1")

    def test_a_fraction_never_rounds_up_to_100(self):
        progress = self.progress()
        progress.update(99, 100)
        self.now = 10.0
        progress.update(99999, 100000)
        self.assertEqual(self.file.getvalue(), "99.99")

    def test_the_lookup_counts_again_with_its_prefix(self):
        progress = self.progress()
        progress.update(10, 10)
        progress.phase()
        progress.update(0, 4, "lookup:")
        progress.update(1, 4, "lookup:")
        self.assertEqual(self.writes[-2:], ["lookup:0", "lookup:25"])


class TimeLeft(unittest.TestCase):
    def test_the_rest_at_the_pace_so_far(self):
        from scanner._utils import time_left
        self.assertEqual(time_left(60, 100, 1100), "10 min 0 s")
        self.assertEqual(time_left(30, 3000, 32543), "4 min 55 s")
        self.assertEqual(time_left(10, 1, 1000), "2 h 46 min")
        self.assertEqual(time_left(0, 0, 10), "unknown")


class FakeFetch:
    """MusicBrainz answers by query; a list gives answers in turn."""

    def __init__(self, answers):
        self.answers = answers
        self.urls = []

    def __call__(self, url, headers):
        self.urls.append(url)
        self.headers = headers
        for needle, answer in self.answers.items():
            if needle in url:
                if isinstance(answer, list):
                    answer = answer.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                status, body, extra = answer if len(answer) == 3 else (*answer, {})
                return status, extra, json.dumps(body).encode()
        return 200, {}, b"{}"


def musicbrainz(fetch, sleeps=None):
    clock = iter(range(0, 10 ** 6))
    return lookup.MusicBrainz("3.0.0", fetch=fetch, sleep=(sleeps.append if sleeps is not None else lambda s: None),
                              clock=lambda: next(clock) * 0.1)


class Lookups(unittest.TestCase):
    def test_only_an_exact_name_counts(self):
        fetch = FakeFetch({"artist%3A%22Opeth": (200, {"artists": [{"name": "Opeth Tribute", "id": "x"}, {"name": "opeth", "id": "o"}]}),
                           "artist%3A%22Nobody": (200, {"artists": [{"name": "Somebody", "id": "s"}]})})
        brainz = musicbrainz(fetch)
        self.assertEqual(brainz.artist("Opeth"), "o")
        self.assertIsNone(brainz.artist("Nobody"))
        self.assertIn("scanner.py/3.0.0", fetch.headers["User-Agent"])

    def test_a_release_needs_its_title_and_credit(self):
        fetch = FakeFetch({"release%3A": (200, {"releases": [
            {"title": "Damnation", "id": "wrong", "artist-credit": [{"name": "Someone"}]},
            {"title": "Damnation", "id": "right", "artist-credit": [{"name": "Opeth"}]},
        ]})})
        self.assertEqual(musicbrainz(fetch).release("Opeth", "Damnation"), "right")

    def test_requests_are_a_second_apart_and_retries_follow_retry_after(self):
        sleeps = []
        fetch = FakeFetch({"artist": [(503, {}, {"Retry-After": "3"}), (200, {"artists": [{"name": "A", "id": "a"}]})]})
        # the retry waits 3 seconds, so no second wait for the interval
        clock_values = iter([0.0, 0.1, 5.0, 5.0, 5.1])
        brainz = lookup.MusicBrainz("3.0.0", fetch=fetch, sleep=sleeps.append, clock=lambda: next(clock_values))
        self.assertEqual(brainz.artist("A"), "a")
        self.assertEqual(sleeps, [3.0])
        brainz2 = lookup.MusicBrainz("3.0.0", fetch=FakeFetch({}), sleep=sleeps.append, clock=iter([0.0, 0.0, 0.25, 0.25, 0.3]).__next__)
        brainz2.artist("A")
        brainz2.artist("B")
        self.assertAlmostEqual(sleeps[-1], 0.75)

    def test_a_short_retry_after_still_backs_off(self):
        # MusicBrainz shedding load says Retry-After: 1 every time
        now = [0.0]
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        busy = (503, {}, {"Retry-After": "1", "X-RateLimit-Who": "search-shed"})
        fetch = FakeFetch({"artist": [busy, busy, busy, (200, {"artists": [{"name": "A", "id": "a"}]})]})
        brainz = lookup.MusicBrainz("3.0.0", fetch=fetch, sleep=sleep, clock=lambda: now[0])
        self.assertEqual(brainz.artist("A"), "a")
        # the retry delays; the time between requests (2, 4, 8 s) adds what
        # the delay leaves
        self.assertEqual(sleeps, [1, 1, 2, 2, 4, 4])

    def test_a_busy_server_stops_the_lookup_after_a_while(self):
        sleeps = []
        busy = (503, {}, {"Retry-After": "1", "X-RateLimit-Who": "search-shed"})
        fetch = FakeFetch({"artist": [busy] * (lookup.RETRIES + 1)})
        with self.assertRaises(lookup.LookupUnavailable) as caught:
            musicbrainz(fetch, sleeps).artist("A")
        self.assertIn("search-shed", str(caught.exception))
        self.assertEqual(len(fetch.urls), lookup.RETRIES + 1)
        # 1 + 2 + 4 + … capped at a minute: about two minutes in all
        self.assertGreaterEqual(sum(s for s in sleeps if s >= 1), 120)

    def test_requests_are_further_apart_after_a_503_until_answers_come(self):
        fetch = FakeFetch({"artist": [(503, {}, {}), (200, {})] + [(200, {})] * 20})
        brainz = musicbrainz(fetch)
        brainz.artist("A")
        self.assertGreater(brainz.interval, brainz.base_interval)
        for _ in range(20):
            brainz.artist("A")
        self.assertEqual(brainz.interval, brainz.base_interval)

    def test_an_unreachable_server_stops_the_lookup(self):
        fetch = FakeFetch({"artist": OSError("no network")})
        with self.assertRaises(lookup.LookupUnavailable):
            musicbrainz(fetch).artist("A")

    def scan_with(self, root, fetch, **options):
        quiet(scanner_cli.scan, str(Path(root) / "music"), str(Path(root) / "out"), sources=musicbrainz(fetch), **options)
        return read_collection(Path(root) / "out")

    def library(self, root):
        music = Path(root) / "music" / "Damnation"
        music.mkdir(parents=True)
        write_flac(music / "01.flac", 10, {"title": "Windowpane", "artist": "Opeth", "album": "Damnation", "tracknumber": "1"})

    def test_a_scan_looks_up_missing_ids_once(self):
        with tempfile.TemporaryDirectory() as root:
            self.library(root)
            fetch = FakeFetch({"artist%3A%22Opeth": (200, {"artists": [{"name": "Opeth", "id": "opeth-id"}]}),
                               "release%3A": (200, {"releases": []})})
            document = self.scan_with(root, fetch)
            (artist,) = document["artists"].values()
            self.assertEqual(artist["mbid"], "opeth-id")
            self.assertEqual(len(fetch.urls), 2)
            self.assertEqual((Path(root) / "out" / "progress.txt").read_text(), "100")
            # found and missed alike: not searched again at the next scan
            self.scan_with(root, fetch)
            self.assertEqual(len(fetch.urls), 2)

    def test_a_miss_is_searched_again_after_30_days(self):
        with tempfile.TemporaryDirectory() as root:
            self.library(root)
            fetch = FakeFetch({})
            self.scan_with(root, fetch)
            saved = state_store.load(str(Path(root) / "out"))
            for kind in ("artists", "albums"):
                for entry in saved["lookups"][kind].values():
                    entry["checked"] -= 31 * lookup.DAY_MS
            state_store.save(str(Path(root) / "out"), saved)
            self.scan_with(root, fetch)
            self.assertEqual(len(fetch.urls), 4)

    def test_without_network_the_scan_still_writes_the_collection(self):
        with tempfile.TemporaryDirectory() as root:
            self.library(root)
            document = self.scan_with(root, FakeFetch({"": OSError("no network")}))
            self.assertEqual(len(document["albums"]), 1)
            saved = state_store.load(str(Path(root) / "out"))
            self.assertEqual(saved["lookups"]["artists"], {})

    def test_no_lookup_makes_no_requests(self):
        with tempfile.TemporaryDirectory() as root:
            self.library(root)
            fetch = FakeFetch({})
            self.scan_with(root, fetch, lookups=False)
            self.assertEqual(fetch.urls, [])

    def test_lookup_only_needs_an_earlier_scan_and_does_not_parse(self):
        with tempfile.TemporaryDirectory() as root:
            self.library(root)
            fetch = FakeFetch({"artist%3A%22Opeth": (200, {"artists": [{"name": "Opeth", "id": "opeth-id"}]})})
            with self.assertRaises(ValueError):
                self.scan_with(root, fetch, lookup_only=True)
            self.scan_with(root, fetch, lookups=False)
            with patch.object(scanner_cli, "parse_file") as parse:
                document = self.scan_with(root, fetch, lookup_only=True)
            parse.assert_not_called()
            self.assertEqual(next(iter(document["artists"].values()))["mbid"], "opeth-id")

    def test_an_id_from_the_tags_is_never_looked_up(self):
        with tempfile.TemporaryDirectory() as root:
            music = Path(root) / "music" / "Damnation"
            music.mkdir(parents=True)
            write_flac(music / "01.flac", 10, {"title": "W", "artist": "Opeth", "album": "Damnation",
                                               "musicbrainz_artistid": "tag-id", "musicbrainz_albumid": "album-id"})
            fetch = FakeFetch({})
            document = self.scan_with(root, fetch)
            self.assertEqual(fetch.urls, [])
            self.assertEqual(next(iter(document["artists"].values()))["mbid"], "tag-id")


def quick(cls, *args, fetch):
    return cls("3.0.0", *args, fetch=fetch, sleep=lambda s: None, clock=lambda: 0.0)


class Down:
    """A source that cannot be used."""
    name = "Down"

    def __init__(self):
        self.calls = 0

    def artist(self, name, recordings=()):
        self.calls += 1
        raise lookup.LookupUnavailable("Down is busy")

    release = artist


class Fixed:
    def __init__(self, name, mbid=None):
        self.name, self.mbid, self.calls = name, mbid, 0

    def artist(self, name, recordings=()):
        self.calls += 1
        return self.mbid

    def release(self, credit, title, recordings=()):
        self.calls += 1
        return self.mbid


def album_document():
    return {
        "artists": {"a1": {"name": "Opeth"}},
        "albums": {"b1": {"title": "Damnation", "credit": "Opeth", "artists": ["a1"],
                          "tracks": [{"title": "Windowpane"}, {"title": "In My Time of Need"}]}},
    }


class OtherSources(unittest.TestCase):
    def test_listenbrainz_takes_only_the_names_asked_for(self):
        fetch = FakeFetch({"recording_name=Windowpane": (200, {
            "artist_credit_name": "Opeth", "artist_mbids": ["opeth-id"], "release_name": "Damnation (Remaster)",
            "release_mbid": "other", "recording_name": "Windowpane"}),
            "recording_name=In+My+Time": (200, {
            "artist_credit_name": "Opeth", "artist_mbids": ["opeth-id"], "release_name": "Damnation",
            "release_mbid": "damnation-id"})})
        brainz = quick(lookup.ListenBrainz, "secret", fetch=fetch)
        tracks = [("Opeth", "Windowpane", "Damnation"), ("Opeth", "In My Time of Need", "Damnation")]
        self.assertEqual(brainz.release("Opeth", "Damnation", tracks), "damnation-id")
        self.assertEqual(brainz.artist("Opeth", tracks), "opeth-id")
        self.assertIsNone(brainz.artist("Opeth Tribute", tracks))
        self.assertEqual(fetch.headers["Authorization"], "Token secret")
        self.assertIn("release_name=Damnation", fetch.urls[0])

    def test_listenbrainz_without_tracks_asks_nothing(self):
        fetch = FakeFetch({})
        self.assertIsNone(quick(lookup.ListenBrainz, "t", fetch=fetch).artist("Opeth", []))
        self.assertEqual(fetch.urls, [])

    def test_a_refused_token_leaves_listenbrainz_out_at_once(self):
        fetch = FakeFetch({"": (401, {"code": 401, "error": "Invalid token"})})
        with self.assertRaises(lookup.LookupUnavailable) as caught:
            quick(lookup.ListenBrainz, "t", fetch=fetch).artist("A", [("A", "x", "y")])
        self.assertIn("Invalid token", str(caught.exception))
        self.assertEqual(len(fetch.urls), 1)

    def test_listenbrainz_waits_for_its_window_when_none_is_left(self):
        sleeps = []
        now = [0.0]
        answer = (200, {}, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-In": "7"})
        fetch = FakeFetch({"": [answer, (200, {})]})
        brainz = lookup.ListenBrainz("3.0.0", "t", fetch=fetch, sleep=sleeps.append, clock=lambda: now[0])
        brainz.artist("A", [("A", "x", "y"), ("A", "z", "y")])
        self.assertEqual(sleeps, [7.0])

    def test_lastfm_takes_an_exact_name_with_an_id_and_hides_its_key(self):
        fetch = FakeFetch({"artist.getinfo": (200, {"artist": {"name": "Opeth", "mbid": "opeth-id"}}),
                           "album.getinfo": (200, {"album": {"name": "Damnation", "artist": "Opeth", "mbid": ""}})})
        fm = quick(lookup.LastFm, "key123", fetch=fetch)
        self.assertEqual(fm.artist("Opeth"), "opeth-id")
        self.assertIsNone(fm.release("Opeth", "Damnation"))
        self.assertIn("autocorrect=0", fetch.urls[0])
        self.assertNotIn("key123", fm._shown(fetch.urls[0]))

    def test_lastfm_retries_when_busy_and_gives_up_on_a_bad_key(self):
        fetch = FakeFetch({"": [(200, {"error": 29, "message": "Rate limit exceeded"}),
                                (200, {"error": 6, "message": "The artist you supplied could not be found"})]})
        self.assertIsNone(quick(lookup.LastFm, "k", fetch=fetch).artist("A"))
        self.assertEqual(len(fetch.urls), 2)
        fetch = FakeFetch({"": (403, {"error": 10, "message": "Invalid API key"})})
        with self.assertRaises(lookup.LookupUnavailable):
            quick(lookup.LastFm, "k", fetch=fetch).artist("A")

    def test_the_next_source_is_asked_when_one_finds_nothing(self):
        first, second, third = Fixed("first"), Fixed("second", "id"), Fixed("third", "other")
        lookups = {"artists": {}, "albums": {}}
        document = album_document()
        self.assertEqual(lookup.run(document, lookups, lookup.Sources([first, second, third]), 1000), 2)
        self.assertEqual((first.calls, second.calls, third.calls), (2, 2, 0))
        self.assertEqual(lookups["artists"]["a1"], {"mbid": "id", "checked": 1000, "source": "second"})

    def test_a_source_that_fails_is_left_out_and_its_misses_are_asked_again(self):
        down, empty = Down(), Fixed("empty")
        lookups = {"artists": {}, "albums": {}}
        with contextlib.redirect_stdout(io.StringIO()):
            found = lookup.run(album_document(), lookups, lookup.Sources([down, empty]), 1000)
        self.assertEqual(found, 0)
        self.assertEqual(down.calls, 1)
        self.assertEqual(empty.calls, 2)
        # not stored as a miss: asked again at the next scan
        self.assertEqual(lookups, {"artists": {}, "albums": {}})

    def test_the_lookup_stops_when_every_source_fails(self):
        with self.assertRaises(lookup.LookupUnavailable), contextlib.redirect_stdout(io.StringIO()):
            lookup.run(album_document(), {"artists": {}, "albums": {}}, lookup.Sources([Down(), Down()]), 1000)

    def test_the_environment_chooses_the_web_services(self):
        self.assertEqual(lookup.configured("3", environ={}).names, ["MusicBrainz"])
        self.assertEqual(lookup.configured("3", environ={"LISTENBRAINZ_TOKEN": "t", "LASTFM_API_KEY": "k"}).names,
                         ["ListenBrainz", "MusicBrainz", "Last.fm"])

    def test_a_skipped_web_service_is_not_asked(self):
        environ = {"LISTENBRAINZ_TOKEN": "t", "LASTFM_API_KEY": "k"}
        self.assertEqual(lookup.configured("3", environ=environ, skip=["musicbrainz"]).names, ["ListenBrainz", "Last.fm"])
        self.assertEqual(lookup.configured("3", environ=environ, skip=lookup.WEB_SERVICES).names, [])
        with self.assertRaises(ValueError):
            lookup.configured("3", environ={}, skip=["discogs"])


HEADER = "id,artist_credit_id,artist_mbids,artist_credit_name,release_mbid,release_name,recording_mbid,recording_name,combined_lookup,score\n"
ROWS = (
    '1,10,{opeth-id},Opeth,damnation-id,Damnation,r1,Windowpane,opethwindowpane,5\n'
    '2,10,{opeth-id},Opeth,damnation-id,Damnation,r2,In My Time of Need,opethinmytimeofneed,5\n'
    '3,10,{opeth-id},Opeth,best-of,Damnation,r3,Death Whispered a Lullaby,x,9\n'
    '4,11,{other-a},Twin,t1,T,r4,X,x,1\n'
    '5,12,{other-b},Twin,t2,T,r5,Y,y,1\n'
    '6,13,"{a-id,b-id}",A & B,ab,Duo,r6,Z,z,1\n'
    '7,14,{c-id},Singer,va-id,Hits,r7,Song,singersong,3\n'
)


def canonical_sources(folder, **environ):
    """The sources for a canonical folder, with web services that find nothing."""
    return lookup.configured("3", folder, environ=environ, fetch=FakeFetch({}), sleep=lambda s: None)


class CanonicalData(unittest.TestCase):
    def dump(self, root, header=True, sub="musicbrainz-canonical-dump-20261217/canonical"):
        folder = Path(root) / "canon" / sub
        folder.mkdir(parents=True)
        (folder / lookup.CANONICAL_FILE).write_text((HEADER if header else "") + ROWS, encoding="utf-8")
        return str(Path(root) / "canon")

    def document(self):
        return {
            "artists": {"a1": {"name": "opeth"}, "a2": {"name": "Twin"}, "a3": {"name": "A & B"}},
            "albums": {
                "b1": {"title": "Damnation", "credit": "Opeth", "tracks": [{"title": "Windowpane"}]},
                "b2": {"title": "Hits", "credit": "Various Artists", "compilation": True,
                       "tracks": [{"title": "Song", "credit": "Singer"}]},
                "b3": {"title": "Nothing", "credit": "Nobody", "tracks": []},
            },
        }

    def test_ids_come_from_the_dump(self):
        for header in (True, False):
            with self.subTest(header=header), tempfile.TemporaryDirectory() as root:
                sources = canonical_sources(self.dump(root, header), LISTENBRAINZ_TOKEN="t")
                self.assertEqual(sources.names, ["canonical data", "ListenBrainz", "MusicBrainz"])
                document, lookups = self.document(), {"artists": {}, "albums": {}}
                self.assertEqual(lookup.run(document, lookups, sources, 1000), 3)
                self.assertEqual(document["artists"]["a1"]["mbid"], "opeth-id")
                # two artists of one name, and a credit of two artists: no match
                self.assertNotIn("mbid", document["artists"]["a2"])
                self.assertNotIn("mbid", document["artists"]["a3"])
                # the release most recordings name
                self.assertEqual(document["albums"]["b1"]["mbid"], "damnation-id")
                self.assertEqual(document["albums"]["b2"]["mbid"], "va-id")
                self.assertEqual(lookups["albums"]["b3"], {"mbid": None, "checked": 1000,
                                                           "sources": ["canonical data", "ListenBrainz", "MusicBrainz"]})

    def answers(self, sources):
        document, lookups = self.document(), {"artists": {}, "albums": {}}
        with contextlib.redirect_stdout(io.StringIO()):
            lookup.run(document, lookups, sources, 1000)
        return ({key: entry.get("mbid") for key, entry in document["artists"].items()},
                {key: entry.get("mbid") for key, entry in document["albums"].items()})

    def test_the_index_is_written_once_per_dump(self):
        with tempfile.TemporaryDirectory() as root:
            folder = self.dump(root)
            csv_path = lookup.find_canonical(folder)
            index_path = Path(csv_path).parent / lookup.INDEX_FILE
            first = self.answers(canonical_sources(folder))
            self.assertTrue(index_path.exists())
            written = index_path.stat().st_mtime_ns
            with patch.object(lookup.Canonical, "_rows", side_effect=AssertionError("the CSV is not read again")):
                self.assertEqual(self.answers(canonical_sources(folder)), first)
            self.assertEqual(index_path.stat().st_mtime_ns, written)
            # a new dump: written again
            Path(csv_path).write_text(HEADER + ROWS.replace("damnation-id", "new-id"), encoding="utf-8")
            os.utime(csv_path, ns=(written + 10 ** 9, written + 10 ** 9))
            self.assertEqual(self.answers(canonical_sources(folder))[1]["b1"], "new-id")

    def test_without_an_index_the_csv_gives_the_same_answers(self):
        with tempfile.TemporaryDirectory() as root:
            folder = self.dump(root)
            indexed = self.answers(canonical_sources(folder))
            with patch.object(lookup, "sqlite3", None):
                self.assertEqual(self.answers(canonical_sources(folder)), indexed)
            with patch.object(lookup.Canonical, "_write_index", side_effect=OSError("disk full")):
                (Path(lookup.find_canonical(folder)).parent / lookup.INDEX_FILE).unlink()
                self.assertEqual(self.answers(canonical_sources(folder)), indexed)

    def test_a_miss_is_searched_again_when_the_dump_changes(self):
        with tempfile.TemporaryDirectory() as root:
            sources = canonical_sources(self.dump(root))
            stamp = sources.refreshed
            lookups = {"artists": {"a2": {"mbid": None, "checked": stamp + 1}}, "albums": {}}
            todo = lookup.candidates(self.document(), lookups, stamp + 2, sources.refreshed)
            self.assertNotIn("a2", [key for _kind, key, _entry in todo])
            lookups["artists"]["a2"]["checked"] = stamp - 1
            todo = lookup.candidates(self.document(), lookups, stamp + 2, sources.refreshed)
            self.assertIn("a2", [key for _kind, key, _entry in todo])

    def test_what_the_dump_has_not_goes_to_the_web_services(self):
        with tempfile.TemporaryDirectory() as root:
            fetch = FakeFetch({"artist%3A%22Twin": (200, {"artists": [{"name": "Twin", "id": "twin-id"}]})})
            sources = lookup.configured("3", self.dump(root), environ={}, fetch=fetch, sleep=lambda s: None)
            document, lookups = self.document(), {"artists": {}, "albums": {}}
            lookup.run(document, lookups, sources, 1000)
            self.assertEqual(document["artists"]["a2"]["mbid"], "twin-id")
            self.assertEqual(lookups["artists"]["a2"]["source"], "MusicBrainz")
            self.assertEqual(lookups["artists"]["a1"]["source"], "canonical data")
            # only what the dump has not: Twin, A & B and the album Nothing
            self.assertEqual(len(fetch.urls), 3)

    def test_a_miss_is_searched_again_with_a_source_that_was_not_asked(self):
        with tempfile.TemporaryDirectory() as root:
            folder = self.dump(root)
            local = lookup.Sources([lookup.Canonical(lookup.find_canonical(folder))])
            # after the dump was put in place
            first = local.refreshed + 1000
            lookups = {"artists": {}, "albums": {}}
            lookup.run(self.document(), lookups, local, first)
            self.assertEqual(lookups["artists"]["a2"], {"mbid": None, "checked": first, "sources": ["canonical data"]})
            # the same sources: not again
            self.assertEqual(lookup.candidates(self.document(), lookups, first + 1, local.refreshed, local.names), [])
            # a web service besides: the misses are asked again, the IDs found are not
            fetch = FakeFetch({"artist%3A%22Twin": (200, {"artists": [{"name": "Twin", "id": "twin-id"}]})})
            sources = lookup.configured("3", folder, environ={}, fetch=fetch, sleep=lambda s: None)
            todo = lookup.candidates(self.document(), lookups, first + 1, sources.refreshed, sources.names)
            self.assertEqual(sorted(key for _kind, key, _entry in todo), ["a2", "a3", "b3"])
            document = self.document()
            lookup.run(document, lookups, sources, first + 1)
            self.assertEqual(document["artists"]["a2"]["mbid"], "twin-id")
            self.assertEqual(lookups["artists"]["a3"]["sources"], ["canonical data", "MusicBrainz"])
            self.assertEqual(lookup.candidates(self.document(), lookups, first + 2, sources.refreshed, sources.names), [])

    def test_a_miss_from_an_earlier_scanner_is_searched_again_once(self):
        lookups = {"artists": {"a1": {"mbid": None, "checked": 1000}}, "albums": {}}
        document = {"artists": {"a1": {"name": "Opeth"}}, "albums": {}}
        self.assertEqual(len(lookup.candidates(document, lookups, 2000, 0, ["MusicBrainz"])), 1)
        lookup.run(document, lookups, lookup.Sources([Fixed("MusicBrainz")]), 2000)
        self.assertEqual(lookup.candidates(document, lookups, 3000, 0, ["MusicBrainz"]), [])

    def test_without_a_dump_the_web_services_are_used(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(lookup.configured("3", str(Path(root) / "missing"), environ={}).names, ["MusicBrainz"])
            self.assertEqual(lookup.configured("3", root, environ={}).names, ["MusicBrainz"])

    def test_a_scan_finds_the_dump_in_the_secure_folder(self):
        with tempfile.TemporaryDirectory() as root:
            music = Path(root) / "music" / "Damnation"
            music.mkdir(parents=True)
            write_flac(music / "01.flac", 10, {"title": "Windowpane", "artist": "Opeth", "album": "Damnation", "tracknumber": "1"})
            folder = Path(root) / "out" / "secure" / "musicbrainz-canonical"
            folder.mkdir(parents=True)
            (folder / lookup.CANONICAL_FILE).write_text(HEADER + ROWS, encoding="utf-8")
            # what the dump has, no request goes out for
            with patch.object(lookup.Source, "_get", side_effect=AssertionError("no request goes out")):
                quiet(scanner_cli.scan, str(Path(root) / "music"), str(Path(root) / "out"))
            document = read_collection(Path(root) / "out")
            self.assertEqual(next(iter(document["albums"].values()))["mbid"], "damnation-id")
            self.assertEqual(next(iter(document["artists"].values()))["mbid"], "opeth-id")


    def test_with_every_web_service_skipped_only_the_dump_is_asked(self):
        with tempfile.TemporaryDirectory() as root:
            music = Path(root) / "music" / "Damnation"
            music.mkdir(parents=True)
            write_flac(music / "01.flac", 10, {"title": "Windowpane", "artist": "Opeth", "album": "Damnation", "tracknumber": "1"})
            write_flac(music / "02.flac", 10, {"title": "Unknown", "artist": "Nobody", "album": "Nowhere", "tracknumber": "1"})
            folder = Path(root) / "out" / "secure" / "musicbrainz-canonical"
            folder.mkdir(parents=True)
            (folder / lookup.CANONICAL_FILE).write_text(HEADER + ROWS, encoding="utf-8")
            args = [str(Path(root) / "music"), "--destpath", str(Path(root) / "out")]
            with patch.object(lookup.Source, "_get", side_effect=AssertionError("no request goes out")):
                quiet(scanner_cli.main, args + ["--skip", "listenbrainz", "--skip", "musicbrainz", "--skip", "lastfm"])
            document = read_collection(Path(root) / "out")
            self.assertEqual({a["name"]: a.get("mbid") for a in document["artists"].values()},
                             {"Opeth": "opeth-id", "Nobody": None})
            # a web service asked again asks what the dump did not have
            asked = []
            with patch.dict(os.environ, {"LISTENBRAINZ_TOKEN": "", "LASTFM_API_KEY": ""}), \
                    patch.object(lookup.MusicBrainz, "artist", side_effect=lambda name, recordings: asked.append(name)), \
                    patch.object(lookup.MusicBrainz, "release", return_value=None):
                quiet(scanner_cli.main, args + ["--lookup-only"])
            self.assertEqual(asked, ["Nobody"])

    def test_without_any_source_nothing_is_looked_up(self):
        with tempfile.TemporaryDirectory() as root:
            music = Path(root) / "music" / "Damnation"
            music.mkdir(parents=True)
            write_flac(music / "01.flac", 10, {"title": "Windowpane", "artist": "Opeth", "album": "Damnation", "tracknumber": "1"})
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch.object(lookup.Source, "_get", side_effect=AssertionError("no request goes out")), \
                    patch.dict(os.environ, {"LISTENBRAINZ_TOKEN": "", "LASTFM_API_KEY": ""}), \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = scanner_cli.main([str(Path(root) / "music"), "--destpath", str(Path(root) / "out"),
                                         "--skip", "musicbrainz"])
            self.assertFalse(code)
            self.assertIn("every web service is skipped", stdout.getvalue())
            self.assertEqual(stderr.getvalue(), "")


class LookupStatus(unittest.TestCase):
    def test_the_lookup_tells_what_it_does(self):
        seen = []
        status = lookup.Status(lambda status, force: seen.append((force, status.as_dict())))
        down, found = Down(), Fixed("Found", "id")
        with contextlib.redirect_stdout(io.StringIO()):
            lookup.run(album_document(), {"artists": {}, "albums": {}}, lookup.Sources([down, found]), 1000, status=status)
        self.assertEqual(seen[0], (True, {"step": "searching", "done": 0, "total": 2, "found": 0}))
        self.assertIn({"step": "searching", "done": 0, "total": 2, "found": 0, "current": "Opeth"},
                      [shown for _force, shown in seen])
        # a source left out is told at once
        self.assertIn((True, {"step": "searching", "done": 0, "total": 2, "found": 0, "source": "Down",
                              "current": "Opeth", "unavailable": ["Down"]}), seen)
        self.assertIn({"step": "searching", "done": 1, "total": 2, "found": 1, "source": "Found",
                       "current": "Opeth", "unavailable": ["Down"]}, [shown for _force, shown in seen])
        self.assertEqual(seen[-1], (True, {"step": "searching", "done": 2, "total": 2, "found": 2, "source": "Found",
                                           "unavailable": ["Down"]}))
        self.assertIn("Opeth \u2013 Damnation", [shown.get("current") for _force, shown in seen])

    def test_indexing_tells_how_much_is_read(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "canon"
            folder.mkdir()
            (folder / lookup.CANONICAL_FILE).write_text(HEADER + ROWS * 200, encoding="utf-8")
            steps = []
            status = lookup.Status(lambda status, force: steps.append((status.step, status.part)))
            document = album_document()
            lookup.run(document, {"artists": {}, "albums": {}}, canonical_sources(str(folder)), 1000, status=status)
            indexing = [part for step, part in steps if step == "indexing"]
            self.assertEqual(indexing[0], 0.0)
            self.assertEqual(indexing[-1], 1.0)
            self.assertEqual(indexing, sorted(indexing))
            self.assertEqual(steps[-1], ("searching", 1.0))
            with patch.object(lookup, "sqlite3", None):
                steps.clear()
                lookup.run(album_document(), {"artists": {}, "albums": {}}, canonical_sources(str(folder)), 1000,
                           status=lookup.Status(lambda status, force: steps.append((status.step, status.part))))
            self.assertIn(("reading", 1.0), steps)


class LookupProgressFile(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.now = [0.0]
        self.progress = io.StringIO()
        self.writer = scanner_cli.LookupProgress(self.root.name, scanner_cli.Progress(self.progress), clock=lambda: self.now[0])
        self.status = lookup.Status(self.writer)

    def shown(self):
        return json.loads(Path(self.writer.path).read_text(encoding="utf-8"))

    def test_written_at_most_once_a_second_and_at_once_for_a_new_step(self):
        self.status.update(step="indexing", part=0.25, source="canonical data")
        self.assertEqual(self.shown()["step"], "indexing")
        self.assertEqual(self.progress.getvalue(), "lookup:25")
        self.status.update(step="searching", part=0.0, total=10)
        self.assertEqual(self.shown()["step"], "searching")
        # a new step counts from 0 again
        self.assertEqual(self.progress.getvalue(), "lookup:0")
        self.now[0] = 0.5
        self.status.update(done=3, found=1)
        self.assertEqual(self.shown()["done"], 0)
        self.assertEqual(self.progress.getvalue(), "lookup:30")
        self.now[0] = 1.5
        self.status.update(done=4, found=1)
        self.assertEqual(self.shown(), {"step": "searching", "done": 4, "total": 10, "found": 1, "source": "canonical data"})
        self.status.update(force=True, unavailable=["MusicBrainz"])
        self.assertEqual(self.shown()["unavailable"], ["MusicBrainz"])
        self.writer.remove()
        self.assertFalse(Path(self.writer.path).exists())

    def test_a_scan_removes_it_when_the_lookup_ends(self):
        root = Path(self.root.name)
        music = root / "music" / "Damnation"
        music.mkdir(parents=True)
        write_flac(music / "01.flac", 10, {"title": "Windowpane", "artist": "Opeth", "album": "Damnation", "tracknumber": "1"})
        out = root / "out"
        out.mkdir()
        (out / scanner_cli.LookupProgress.FILE).write_text("{}", encoding="utf-8")
        written = []
        real = scanner_cli.LookupProgress.__call__

        def spy(writer, status, force=False):
            real(writer, status, force)
            if Path(writer.path).exists():
                written.append(json.loads(Path(writer.path).read_text(encoding="utf-8")))

        fetch = FakeFetch({"artist%3A%22Opeth": (200, {"artists": [{"name": "Opeth", "id": "opeth-id"}]})})
        with patch.object(scanner_cli.LookupProgress, "__call__", spy):
            quiet(scanner_cli.scan, str(root / "music"), str(out), sources=musicbrainz(fetch))
        self.assertEqual(written[-1]["found"], 1)
        self.assertEqual(written[-1]["source"], "MusicBrainz")
        self.assertFalse((out / scanner_cli.LookupProgress.FILE).exists())
        self.assertEqual((out / "progress.txt").read_text(), "100")


if __name__ == "__main__":
    unittest.main()
