import json
import tempfile
import unittest
from pathlib import Path

from tests.test_cue import scanner_cli, write_flac


def scan(root, only=None):
    destination = Path(root) / "db"
    scanner_cli.scan(str(Path(root) / "music"), str(destination), only=only)
    tracks = json.loads((destination / "node-music.json").read_text(encoding="utf-8"))
    return sorted(track["path"].replace("\\", "/") for track in tracks)


def album(root, folder, *titles):
    path = Path(root) / "music" / folder
    path.mkdir(parents=True, exist_ok=True)
    for number, title in enumerate(titles, start=1):
        write_flac(
            path / "{:02} {}.flac".format(number, title),
            60,
            {"title": title, "artist": "Opeth", "album": folder, "tracknumber": str(number)},
        )
    return path


class OnlyTests(unittest.TestCase):
    def test_scans_only_the_given_folders_and_keeps_the_rest(self):
        with tempfile.TemporaryDirectory() as root:
            album(root, "Opeth/Damnation", "Windowpane")
            old = album(root, "Opeth/Deliverance", "Wreath")
            self.assertEqual(
                scan(root),
                ["/Opeth/Damnation/01 Windowpane.flac", "/Opeth/Deliverance/01 Wreath.flac"],
            )
            # a new album, and one that changed: the other stays as scanned
            album(root, "Opeth/Ghost Reveries", "Ghost of Perdition")
            (old / "01 Wreath.flac").unlink()
            album(root, "Opeth/Deliverance", "Deliverance")
            (Path(root) / "music/Opeth/Damnation/01 Windowpane.flac").unlink()
            self.assertEqual(
                scan(root, ["Opeth/Ghost Reveries", "Opeth/Deliverance"]),
                [
                    "/Opeth/Damnation/01 Windowpane.flac",
                    "/Opeth/Deliverance/01 Deliverance.flac",
                    "/Opeth/Ghost Reveries/01 Ghost of Perdition.flac",
                ],
            )

    def test_a_removed_folder_loses_its_tracks(self):
        with tempfile.TemporaryDirectory() as root:
            gone = album(root, "Opeth/Damnation", "Windowpane")
            album(root, "Opeth/Deliverance", "Wreath")
            scan(root)
            (gone / "01 Windowpane.flac").unlink()
            gone.rmdir()
            self.assertEqual(
                scan(root, ["Opeth/Damnation"]),
                ["/Opeth/Deliverance/01 Wreath.flac"],
            )

    def test_a_folder_with_a_similar_name_is_not_touched(self):
        with tempfile.TemporaryDirectory() as root:
            album(root, "Opeth/Damnation", "Windowpane")
            album(root, "Opeth/Damnation (Live)", "Windowpane")
            scan(root)
            self.assertEqual(len(scan(root, ["Opeth/Damnation"])), 2)

    def test_without_an_earlier_scan_it_scans_everything(self):
        with tempfile.TemporaryDirectory() as root:
            album(root, "Opeth/Damnation", "Windowpane")
            album(root, "Opeth/Deliverance", "Wreath")
            self.assertEqual(len(scan(root, ["Opeth/Damnation"])), 2)

    def test_a_folder_outside_the_music_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            album(root, "Opeth/Damnation", "Windowpane")
            scan(root)
            with self.assertRaises(ValueError):
                scan(root, ["../elsewhere"])

    def test_the_command_line_takes_several_folders(self):
        with tempfile.TemporaryDirectory() as root:
            album(root, "A", "One")
            album(root, "B", "Two")
            destination = str(Path(root) / "db")
            music = str(Path(root) / "music")
            scanner_cli.main([music, "--destpath", destination])
            album(root, "C", "Three")
            scanner_cli.main([music, "--destpath", destination, "--only", "C", "--only", "B"])
            self.assertEqual(len(scan_result(destination)), 3)


def scan_result(destination):
    return json.loads((Path(destination) / "node-music.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
