import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from mapcombiner.contracts import write_json


class JsonWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'queue.json'
        write_json(self.path, {'old': True})

    @unittest.skipUnless(os.name == 'nt', 'Windows file sharing semantics')
    def test_write_recovers_when_reader_releases_file(self):
        reader = self.path.open('rb')
        self.addCleanup(reader.close)
        with patch('mapcombiner.contracts.time.sleep', side_effect=lambda _: reader.close()) as wait, \
                patch('mapcombiner.contracts.os.replace', wraps=os.replace) as replace:
            write_json(self.path, {'new': True})
        self.assertEqual(wait.call_count, 1)
        self.assertEqual(replace.call_count, 2)
        self.assertEqual(json.loads(self.path.read_text()), {'new': True})

    @unittest.skipUnless(os.name == 'nt', 'Windows file sharing semantics')
    def test_permanent_lock_keeps_old_state_and_has_bounded_retry(self):
        before = self.path.read_bytes()
        with self.path.open('rb'), patch('mapcombiner.contracts.time.sleep') as wait, \
                patch('mapcombiner.contracts.os.replace', wraps=os.replace) as replace:
            with self.assertRaises(PermissionError):
                write_json(self.path, {'new': True})
        self.assertEqual(wait.call_count, 10)
        self.assertEqual(replace.call_count, 11)
        self.assertEqual(self.path.read_bytes(), before)

    def test_other_io_error_is_not_retried(self):
        with patch('mapcombiner.contracts.os.replace', side_effect=OSError('disk error')) as replace, \
                patch('mapcombiner.contracts.time.sleep') as wait:
            with self.assertRaises(OSError):
                write_json(self.path, {'new': True})
        self.assertEqual(replace.call_count, 1)
        wait.assert_not_called()
