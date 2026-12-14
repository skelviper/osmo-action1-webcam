"""Annex B packets to the local LumaCam console, kept in a short RAM ring."""

import mmap
import re
import struct
import time

SLOT = 1024 * 1024
COUNT = 24
START = re.compile(b"\0\0\0?\1([\x07\x27\x47\x67])")


class Feed:
    def __init__(self):
        self.buf = mmap.mmap(-1, 32 + COUNT * SLOT, tagname=r"Local\LumaCam.Osmo1.AVC")
        self.reset()

    def reset(self):
        self.buf[:32] = bytes(32)
        self.counter = 0
        self.codec = 0

    def write(self, pkt, width, height, fps, raw):
        if raw or pkt.size > SLOT - 24:
            if self.counter:
                self.reset()
            return
        data = bytes(pkt)
        # The camera repeats its parameter sets on IDR frames.
        sps = START.search(data, 0, 1024)
        if sps:
            self.codec = int.from_bytes(data[sps.end() : sps.end() + 3], "big")
        if not self.codec:
            return
        self.counter += 1
        stamp = time.monotonic_ns()
        offset = 32 + (self.counter % COUNT) * SLOT
        struct.pack_into("<QQII", self.buf, offset, 0, stamp, len(data), int(bool(sps)))
        self.buf[offset + 24 : offset + 24 + len(data)] = data
        struct.pack_into("<Q", self.buf, offset, self.counter)
        struct.pack_into(
            "<QQIIII", self.buf, 0, self.counter, stamp, width, height, fps, self.codec
        )
