import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from mutagen.id3 import ID3, TALB, TIT2, TPE1, TXXX


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCANNER_SPEC = importlib.util.spec_from_file_location(
    "scanner_cli", PROJECT_ROOT / "scanner.py"
)
scanner_cli = importlib.util.module_from_spec(SCANNER_SPEC)
SCANNER_SPEC.loader.exec_module(scanner_cli)

# MPEG-1 Layer III, 128 kbit/s, 44.1 kHz: 417 bytes a frame
FRAME = bytes([0xFF, 0xFB, 0x90, 0x64]) + bytes(413)


class Mp3ReplayGainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def scan(self, gains):
        target = self.root / "track.mp3"
        target.write_bytes(FRAME * 40)
        tags = ID3()
        tags.add(TPE1(encoding=3, text=["Opeth"]))
        tags.add(TALB(encoding=3, text=["Damnation"]))
        tags.add(TIT2(encoding=3, text=["Windowpane"]))
        for desc, value in gains.items():
            tags.add(TXXX(encoding=3, desc=desc, text=[value]))
        tags.save(target)
        pattern, parser, module = scanner_cli.PARSERS[0]
        self.assertEqual(pattern, "*.mp3")
        return json.loads(
            scanner_cli.parse_file(str(target), parser, module, str(self.root))
        )

    def test_reads_gains_written_in_capitals(self):
        # as foobar2000 and node-mp3stream write them
        track = self.scan(
            {
                "REPLAYGAIN_TRACK_GAIN": "-10.03 dB",
                "REPLAYGAIN_ALBUM_GAIN": "-9.84 dB",
            }
        )
        self.assertEqual(track["trackgain"], -10.03)
        self.assertEqual(track["albumgain"], -9.84)

    def test_reads_gains_written_in_lower_case(self):
        track = self.scan(
            {
                "replaygain_track_gain": "-5.70 dB",
                "replaygain_album_gain": "-6.60 dB",
            }
        )
        self.assertEqual(track["trackgain"], -5.7)
        self.assertEqual(track["albumgain"], -6.6)

    def test_without_gains_there_are_none(self):
        track = self.scan({})
        self.assertIsNone(track["trackgain"])
        self.assertIsNone(track["albumgain"])


if __name__ == "__main__":
    unittest.main()
