import contextlib
import importlib.util
import io
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCANNER_SPEC = importlib.util.spec_from_file_location(
    "scanner_cli", PROJECT_ROOT / "scanner.py"
)
scanner_cli = importlib.util.module_from_spec(SCANNER_SPEC)
SCANNER_SPEC.loader.exec_module(scanner_cli)


class ScannerTests(unittest.TestCase):
    def test_file_error_is_reported_and_scan_continues(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "music"
            destination = Path(temp_dir) / "output"
            root.mkdir()
            (root / "broken.mp3").touch()
            (root / "good.MP3").touch()
            errors = io.StringIO()

            def parse_file(filename, _parser, _track_module, _rootpath):
                if Path(filename).name == "broken.mp3":
                    raise ValueError("invalid track metadata")
                return {"title": Path(filename).name, "path": "/" + Path(filename).name}

            logger = logging.Logger("scanner-test")
            logger.addHandler(logging.NullHandler())
            with patch.object(scanner_cli, "parse_file", side_effect=parse_file):
                with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
                    scanner_cli.scan(
                        str(root),
                        str(destination),
                        logger=logger,
                        lookups=False,
                    )

            message = errors.getvalue()
            self.assertIn(str(root / "broken.mp3"), message)
            self.assertIn("ValueError", message)
            self.assertIn("invalid track metadata", message)
            with (destination / scanner_cli.OUTPUT_FILE).open(
                encoding="utf-8"
            ) as output_file:
                document = json.load(output_file)
            titles = [track["title"] for album in document["albums"].values() for track in album["tracks"]]
            self.assertEqual(titles, ["good.MP3"])

    def test_empty_scan_writes_valid_output_and_complete_progress(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "music"
            destination = Path(temp_dir) / "output"
            root.mkdir()

            with contextlib.redirect_stdout(io.StringIO()):
                scanner_cli.scan(str(root), str(destination))

            with (destination / scanner_cli.OUTPUT_FILE).open(
                encoding="utf-8"
            ) as output_file:
                document = json.load(output_file)
            self.assertEqual(document["version"], 2)
            self.assertEqual(document["artists"], {})
            self.assertEqual(document["albums"], {})
            self.assertEqual(
                (destination / "progress.txt").read_text(encoding="utf-8"),
                "100",
            )


if __name__ == "__main__":
    unittest.main()
