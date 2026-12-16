import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from mutagen.flac import FLAC
from mutagen.id3 import ID3, TPE1, TPE2, TXXX
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4FreeForm
from mutagen.oggvorbis import OggVorbis


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLES = PROJECT_ROOT / "test-files"
SCANNER_SPEC = importlib.util.spec_from_file_location(
    "scanner_cli", PROJECT_ROOT / "scanner.py"
)
scanner_cli = importlib.util.module_from_spec(SCANNER_SPEC)
SCANNER_SPEC.loader.exec_module(scanner_cli)

ANNEKE = "7ec864b4-660c-45d1-98af-bac9a8bf972d"
DANNY = "2f2a2bbd-7ea7-4a3f-8d4b-1c3f5f2e3a11"
RELEASE = "0b4f3a8e-1d2c-4c55-9a8e-3f6c2b1d7e90"
DUO = "Anneke van Giersbergen & Danny Cavanagh"
NAMES = ["Anneke van Giersbergen", "Danny Cavanagh"]


def first(folder):
    return sorted((SAMPLES / folder).iterdir())[0]


class ArtistTagTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def copy(self, folder):
        source = first(folder)
        target = self.root / ("track" + source.suffix)
        shutil.copy(source, target)
        return target

    def scan(self, target):
        for pattern, parser, module in scanner_cli.PARSERS:
            if target.match(pattern):
                record = scanner_cli.parse_file(
                    str(target), parser, module, str(self.root)
                )
                return json.loads(record)
        raise AssertionError("no parser for " + target.name)

    def assert_duo(self, track):
        self.assertEqual(track["albumartist"], DUO)
        self.assertEqual(track["albumartists"], NAMES)
        self.assertEqual(track["artists"], NAMES)
        self.assertEqual(track["albumartistmbids"], [ANNEKE, DANNY])
        self.assertEqual(track["artistmbids"], [ANNEKE, DANNY])
        # a collaboration has no single artist to look up
        self.assertIsNone(track["artistmbid"])
        self.assertEqual(track["albummbid"], RELEASE)

    def tag_vorbis(self, song):
        song["artist"] = DUO
        song["albumartist"] = DUO
        song["artists"] = NAMES
        song["albumartists"] = NAMES
        song["musicbrainz_artistid"] = [ANNEKE, DANNY]
        song["musicbrainz_albumartistid"] = [ANNEKE, DANNY]
        song["musicbrainz_albumid"] = RELEASE
        song.save()

    def test_flac_reads_every_artist_and_their_ids(self):
        target = self.copy("flac")
        self.tag_vorbis(FLAC(target))
        self.assert_duo(self.scan(target))

    def test_ogg_reads_every_artist_and_their_ids(self):
        target = self.copy("ogg")
        self.tag_vorbis(OggVorbis(target))
        self.assert_duo(self.scan(target))

    def test_mp3_reads_every_artist_and_their_ids(self):
        target = self.copy("mp3")
        tags = ID3(target)
        tags.delall("TPE1")
        tags.delall("TPE2")
        tags.add(TPE1(encoding=3, text=[DUO]))
        tags.add(TPE2(encoding=3, text=[DUO]))
        tags.add(TXXX(encoding=3, desc="ARTISTS", text=NAMES))
        tags.add(TXXX(encoding=3, desc="ALBUMARTISTS", text=NAMES))
        # ID3 v2.3 files join multiple IDs with a slash
        ids = ANNEKE + "/" + DANNY
        tags.add(TXXX(encoding=3, desc="MusicBrainz Artist Id", text=[ids]))
        tags.add(
            TXXX(encoding=3, desc="MusicBrainz Album Artist Id", text=[ids])
        )
        tags.add(TXXX(encoding=3, desc="MusicBrainz Album Id", text=[RELEASE]))
        tags.save(target)
        self.assert_duo(self.scan(target))

    def test_m4a_reads_every_artist_and_their_ids(self):
        target = self.copy("m4a")
        song = MP4(target)

        def freeform(*values):
            return [MP4FreeForm(value.encode("utf-8")) for value in values]

        song["\xa9ART"] = [DUO]
        song["aART"] = [DUO]
        prefix = "----:com.apple.iTunes:"
        song[prefix + "ARTISTS"] = freeform(*NAMES)
        song[prefix + "ALBUMARTISTS"] = freeform(*NAMES)
        song[prefix + "MusicBrainz Artist Id"] = freeform(ANNEKE, DANNY)
        song[prefix + "MusicBrainz Album Artist Id"] = freeform(ANNEKE, DANNY)
        song[prefix + "MusicBrainz Album Id"] = freeform(RELEASE)
        song.save()
        self.assert_duo(self.scan(target))

    def test_a_single_album_artist_gives_its_id(self):
        target = self.copy("flac")
        song = FLAC(target)
        song["albumartist"] = "Anneke van Giersbergen"
        song["musicbrainz_albumartistid"] = ANNEKE
        song["musicbrainz_artistid"] = [ANNEKE, DANNY]
        song.save()
        track = self.scan(target)
        self.assertEqual(track["artistmbid"], ANNEKE)
        self.assertEqual(track["albumartists"], ["Anneke van Giersbergen"])

    def test_without_extra_tags_the_lists_hold_the_plain_tags(self):
        target = self.copy("mp3")
        track = self.scan(target)
        self.assertEqual(track["artists"], [track["artist"]])
        self.assertEqual(track["albumartists"], [track["albumartist"]])
        self.assertEqual(track["artistmbids"], [])
        self.assertEqual(track["albumartistmbids"], [])
        self.assertIsNone(track["artistmbid"])
        self.assertIsNone(track["albummbid"])


if __name__ == "__main__":
    unittest.main()
