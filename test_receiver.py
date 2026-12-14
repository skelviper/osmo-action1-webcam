"""Offline checks for pairing selection, stream guards and AC101 recovery."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import direct
import story
from action import frame


class GuardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.mark = Path(temp.name) / "test.pending"
        self.sent = []
        for change in (
            patch.object(story, "MARK", self.mark),
            patch.object(story, "ip", return_value=["192.0.2.10"]),
        ):
            change.start()
            self.addCleanup(change.stop)

    def new(self, cleanup=False):
        self.session = story.Story(
            "full", threading.Event(), lambda _: None, cleanup=cleanup
        )
        self.session.last_info = 0
        self.session.live = False
        self.session.read = b"\0" + story.DEFAULT
        return self.session

    def tick(self, t):
        return self.session.tick(t, lambda cmd, p, *a, **k: self.sent.append((cmd, p)))

    def test_busy_or_other_configuration(self):
        for busy, recording, old in (
            (True, False, story.DEFAULT),
            (False, True, story.DEFAULT),
            (False, False, bytes(9)),
        ):
            c = self.new()
            c.live = busy
            c.unsafe = recording
            c.read = b"\0" + old
            self.assertFalse(self.tick(0.1))
            self.assertFalse(self.mark.exists())
            self.assertFalse(self.sent)

    def test_mismatched_sd_readback(self):
        c = self.new()
        self.tick(0.1)
        self.assertTrue(self.mark.exists())
        c.read = b"\0" + c.request[:7] + b"\1\0"
        self.tick(0.9)
        self.tick(2.5)
        self.assertNotIn((story.CMD, story.START), self.sent)
        self.assertTrue(c.failure)

    def test_restore_after_reboot_only_for_owned_session(self):
        c = self.new(True)
        c.read = b"\0" + story.DEFAULT[:2] + c.request[2:5] + story.DEFAULT[5:]
        self.mark.write_text(c.request.hex())
        self.tick(0.1)
        self.assertEqual(self.sent, [(story.CMD, story.configure(story.DEFAULT))])
        c.read = b"\0" + story.DEFAULT
        self.assertFalse(self.tick(0.2))
        self.assertFalse(self.mark.exists())
        self.sent.clear()
        c = self.new(True)
        c.read = b"\0" + story.options("film")
        self.assertFalse(self.tick(0.1))
        self.assertFalse(self.sent)

    def test_camera_status_split_recording(self):
        c = self.new()
        status = frame(bytes([1, 2, 1, 0, 128, 2, 128]), bytes([128]) + bytes(30))
        c.feed(5, bytes(20) + status[:13])
        c.feed(5, bytes(4) + b"\x08\0" + bytes(14) + status[13:])
        self.assertTrue(c.unsafe)
        self.assertFalse(self.tick(0.1))
        self.assertFalse(self.sent)

    def test_discovery(self):
        with patch.object(direct, "TARGET", ""):
            self.assertTrue(direct.matches("OsmoAction-ABC123"))
            self.assertFalse(direct.matches("OsmoAction4-ABC123"))
            self.assertFalse(direct.matches("OsmoPocket-ABC123"))


if __name__ == "__main__":
    unittest.main()
