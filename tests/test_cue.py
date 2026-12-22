import contextlib
import importlib.util
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path

from mutagen.flac import FLAC

import scanner.cue as cue

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCANNER_SPEC = importlib.util.spec_from_file_location("scanner_cli_cue", PROJECT_ROOT / "scanner.py")
scanner_cli = importlib.util.module_from_spec(SCANNER_SPEC)
SCANNER_SPEC.loader.exec_module(scanner_cli)


def write_flac(path, seconds, tags):
    """A FLAC file without audio frames: STREAMINFO for the length, then tags."""
    rate = 44100
    samples = rate * seconds
    info = struct.pack(">HH", 4096, 4096) + b"\x00\x00\x00" * 2
    # 20 bits rate, 3 bits channels-1, 5 bits bits-1, 36 bits samples
    packed = (rate << 44) | (1 << 41) | (15 << 36) | samples
    info += packed.to_bytes(8, "big") + b"\x00" * 16
    header = bytes([0x80, 0, 0, len(info)])
    Path(path).write_bytes(b"fLaC" + header + info)
    song = FLAC(path)
    for key, value in tags.items():
        song[key] = value
    song.save()


EAC = "\r\n".join(
    [
        'REM GENRE "Progressive Metal"',
        "REM DATE 2001",
        "REM REPLAYGAIN_ALBUM_GAIN -8.21 dB",
        'PERFORMER "Opeth"',
        'TITLE "Blackwater Park"',
        'FILE "Opeth - Blackwater Park.wav" WAVE',
        "  TRACK 01 AUDIO",
        '    TITLE "The Leper Affinity"',
        "    REM REPLAYGAIN_TRACK_GAIN -7.50 dB",
        "    INDEX 01 00:00:00",
        "  TRACK 02 AUDIO",
        '    TITLE "Bleak"',
        "    INDEX 00 10:21:60",
        "    INDEX 01 10:23:00",
        "  TRACK 03 AUDIO",
        '    TITLE "Café"',
        "    INDEX 01 19:39:37",
    ]
)


def flatten(document):
    """The tracks of a format 2 collection, each with its album's fields, as
    format 1 gave them."""
    tracks = []
    for album in document["albums"].values():
        for track in album["tracks"]:
            folder = album.get("folder") or ""
            tracks.append(
                dict(
                    track,
                    album=album.get("title"),
                    albumartist=album.get("credit"),
                    albumgain=album.get("albumgain"),
                    path=(folder + "/" if folder else "") + track["file"],
                )
            )
    return tracks


def read_collection(destination):
    with (Path(destination) / scanner_cli.OUTPUT_FILE).open(encoding="utf-8") as output:
        return json.load(output)


def scan(root, **options):
    destination = Path(root) / "out"
    with contextlib.redirect_stdout(io.StringIO()):
        scanner_cli.scan(str(Path(root) / "music"), str(destination), lookups=False, **options)
    return sorted(
        flatten(read_collection(destination)),
        key=lambda track: (track.get("disc") or 1, track.get("number") or 0, track.get("title") or ""),
    )


class CueTests(unittest.TestCase):
    def test_reads_an_exact_audio_copy_sheet_in_the_windows_code_page(self):
        sheet = cue.parse(cue.decode(EAC.encode("cp1252")))
        self.assertEqual(sheet["performer"], "Opeth")
        self.assertEqual(sheet["albumgain"], -8.21)
        self.assertEqual([t["title"] for t in sheet["files"][0]["tracks"]], ["The Leper Affinity", "Bleak", "Café"])
        self.assertEqual(sheet["files"][0]["tracks"][1]["pregap"], 621.8)

    def test_segments_run_from_index_01_to_the_next(self):
        parts = cue.segments(cue.parse(EAC))
        self.assertEqual([(t["number"], start, end) for _, t, start, end in parts][:2], [(1, 0, 623), (2, 623, 1179 + 37 / 75)])

    def test_audio_before_track_1_is_a_hidden_track(self):
        parts = cue.segments(cue.parse('FILE "a.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 03:10:00'))
        self.assertEqual([(t["number"], start, end) for _, t, start, end in parts], [(0, 0, 190), (1, 190, None)])
        short = cue.segments(cue.parse('FILE "a.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:01:00'))
        self.assertEqual([t["number"] for _, t, _, _ in short], [1])

    def test_finds_a_converted_file_or_the_only_one(self):
        files = ["/m/A/Album.flac"]
        self.assertEqual(cue.resolve_file("Album.wav", "/m/A", files), "/m/A/Album.flac")
        self.assertEqual(cue.resolve_file("Other.wav", "/m/A", files), "/m/A/Album.flac")
        self.assertIsNone(cue.resolve_file("x.wav", "/m/A", files + ["/m/A/Two.flac"]))


class TrackNumberTests(unittest.TestCase):
    def test_reads_the_number_before_a_total(self):
        from scanner._utils import track_number
        self.assertEqual([track_number(v) for v in ["3", "3/12", "3\\12", " 4 ", None, "", "A1"]], [3, 3, 3, 4, None, None, None])


class ScanTests(unittest.TestCase):
    def test_a_cue_sheet_splits_its_file_into_tracks(self):
        with tempfile.TemporaryDirectory() as root:
            album = Path(root) / "music" / "Opeth - Blackwater Park"
            album.mkdir(parents=True)
            write_flac(album / "Opeth - Blackwater Park.flac", 1500, {"album": "x", "title": "x", "tracknumber": "1"})
            (album / "Opeth - Blackwater Park.cue").write_bytes(EAC.encode("cp1252"))
            tracks = scan(root)
            self.assertEqual([t["title"] for t in tracks], ["The Leper Affinity", "Bleak", "Café"])
            self.assertEqual(
                [(t["start"], t["end"]) for t in tracks],
                [(0, 623), (623, 1179 + 37 / 75), (1179 + 37 / 75, 1500)],
            )
            self.assertEqual(tracks[0]["album"], "Blackwater Park")
            self.assertEqual(tracks[0]["albumartist"], "Opeth")
            self.assertEqual(tracks[0]["trackgain"], -7.5)
            self.assertEqual(tracks[0]["albumgain"], -8.21)
            self.assertEqual(tracks[1]["duration"], round(556.4933333333333 * 1000))
            self.assertEqual(len({t["id"] for t in tracks}), 3)
            self.assertTrue(all(t["path"].endswith("Opeth - Blackwater Park.flac") for t in tracks))

    def test_an_embedded_cue_sheet_splits_a_flac_file(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "music").mkdir()
            sheet = 'PERFORMER "Ulver"\nTITLE "Shadows"\nFILE "x.wav" WAVE\nTRACK 01 AUDIO\nTITLE "One"\nINDEX 01 00:00:00\nTRACK 02 AUDIO\nTITLE "Two"\nINDEX 01 01:00:00\n'
            write_flac(Path(root) / "music" / "a.flac", 120, {"album": "x", "title": "x", "tracknumber": "1", "cuesheet": sheet})
            tracks = scan(root)
            self.assertEqual([(t["title"], t["start"], t["end"]) for t in tracks], [("One", 0, 60), ("Two", 60, 120)])
            self.assertNotIn("cuesheet", tracks[0])

    def test_a_file_without_track_number_title_or_album_is_split(self):
        with tempfile.TemporaryDirectory() as root:
            album = Path(root) / "music" / "Opeth - Blackwater Park"
            album.mkdir(parents=True)
            write_flac(album / "Opeth - Blackwater Park.flac", 1500, {})
            (album / "Opeth - Blackwater Park.cue").write_bytes(EAC.encode("cp1252"))
            tracks = scan(root)
            self.assertEqual([(t["number"], t["title"]) for t in tracks], [(1, "The Leper Affinity"), (2, "Bleak"), (3, "Café")])
            self.assertEqual(tracks[0]["album"], "Blackwater Park")

    def test_a_flac_file_without_track_number_is_still_scanned(self):
        with tempfile.TemporaryDirectory() as root:
            music = Path(root) / "music"
            music.mkdir()
            write_flac(music / "1.flac", 10, {"album": "A", "title": "T", "albumartist": "B"})
            tracks = scan(root)
            self.assertEqual([(t["title"], t.get("number")) for t in tracks], [("T", None)])

    def test_both_album_artist_spellings_count(self):
        with tempfile.TemporaryDirectory() as root:
            music = Path(root) / "music"
            music.mkdir()
            write_flac(music / "1.flac", 10, {"album": "A", "title": "T", "tracknumber": "1", "album artist": "Spaced"})
            write_flac(music / "2.flac", 10, {"album": "A", "title": "U", "tracknumber": "2", "albumartist": "Joined"})
            tracks = scan(root)
            self.assertEqual([t["albumartist"] for t in tracks], ["Spaced", "Joined"])
            self.assertNotIn("start", tracks[0])


if __name__ == "__main__":
    unittest.main()
