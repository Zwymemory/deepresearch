"""Exercise local file handling only, without prompting or contacting TypeSafe."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jev_key


class JevKeyTest(unittest.TestCase):
    @patch("jev_key.validate", return_value=401)
    def test_existing_key_survives_a_failed_check(self, validate):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "jev.key")
            path.write_bytes(b"old")
            with self.assertRaisesRegex(SystemExit, "HTTP 401"):
                jev_key.save(path.parent, b"new-fixture")
            self.assertEqual(path.read_bytes(), b"old")
            validate.assert_called_once_with(b"new-fixture")

    @patch("jev_key.validate", return_value=200)
    def test_validated_key_has_private_permissions(self, validate):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp, "local")
            jev_key.save(folder, b"Bearer private-fixture\n")
            key = folder / "jev.key"
            validate.assert_called_once_with(b"private-fixture")
            self.assertEqual(key.read_bytes(), b"private-fixture\n")
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)

    @patch("jev_key.validate")
    def test_cancelled_input_makes_no_request(self, validate):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                jev_key.save(Path(tmp), b"\n")
            validate.assert_not_called()
