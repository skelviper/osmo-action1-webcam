import collections
import contextlib
import functools
import operator
import random
import socket
import struct
import time

from action import frame, identity, pack
from direct import ip


def u(b, n=0):
    return int.from_bytes(b[n : n + 2], "little")


def header(kind, session, seq, body):
    h = struct.pack("<HHHB", 0x8008 + len(body), session, seq & 65535, kind)
    return h + bytes([functools.reduce(operator.xor, h)]) + body


def stream(seconds=7, stop=None, control=None):
    addr = control.host if control else next(i for i in ip() if i != "192.168.2.1")
    peer = "192.168.2.1"
    with contextlib.suppress(OSError), socket.create_connection(
        (peer, 7001), timeout=1, source_address=(addr, 0)
    ) as t:
        t.sendall(
            frame(bytes.fromhex("02079280400745"), pack(identity()) + pack("osmo"))
        )
        time.sleep(0.4)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((addr, 0))
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 2**20)
        s.connect((peer, 9004))
        session = random.randrange(4096, 65535)
        base = random.randrange(4096, 60000, 8)
        syn = struct.pack("<H", base) + bytes.fromhex(
            "64006400c005140000640000019001c005140000640014006400c00514000064000101040102"
        )
        s.settimeout(0.32)
        for i in range(10):
            if stop and stop.is_set():
                return
            s.send(header(0, session, 8 * i, syn))
            try:
                d = s.recv(65535)
            except TimeoutError:
                continue
            if len(d) > 7 and d[6] == 0:
                break
        else:
            raise RuntimeError("camera handshake missing")
        seq = base

        def send(cmd, data, flag=64, reply=None):
            nonlocal n, seq
            n += 1
            seq = (seq + 8) & 65535
            fields = struct.pack("<BBHBBB", 2, 1, 0x8000 + (n % 32768), flag, *cmd)
            if reply is not None:
                fields = (
                    bytes((reply[5], reply[4]))
                    + reply[6:8]
                    + bytes((128,))
                    + reply[9:11]
                )
            msg = frame(fields, data)
            body = (
                struct.pack("<HHIBBH", (seq - 8) & 65535, seq, 0, n % 256, 1, 0) + msg
            )
            s.send(header(5, session, seq, body))

        main_stream = getattr(control, "video", False)
        s.settimeout(0.006 if main_stream else 0.02)
        interval = getattr(control, "interval", 0.002) if main_stream else 0.03
        video_ack = None
        v = w = n = 0
        begin = ack = ping = time.perf_counter()
        last = begin
        cnt = collections.Counter()
        sizes = collections.Counter()
        while not seconds or time.perf_counter() - begin < seconds:
            now = time.perf_counter()
            if control:
                if not control.tick(now - begin, send):
                    return
                if control.ready:
                    yield None, None
            elif stop and stop.is_set():
                return
            elif now - last > 5:
                raise TimeoutError("no video")
            if now - ack >= interval:
                s.send(
                    header(
                        4,
                        session,
                        0,
                        b"".join(struct.pack("<HHI", x, x, 0) for x in [v, w, base])
                        + bytes(2),
                    )
                )
                ack = now
            if now - ping >= 0.5 and (control is None or control.preview):
                send((0, 0), bytes([1, 0]), 0)
                ping = now
            try:
                d = s.recv(65535)
            except TimeoutError:
                continue
            while len(d) >= 8:
                l = u(d) & 0x3FFF
                if l < 8 or l > len(d):
                    break
                k = d[6]
                if k == 1 and l == 34:
                    v = u(d, 10) if video_ack is None else video_ack
                    w = u(d, 18)
                elif main_stream and k == 2 and l >= 20:
                    received = u(d, 10)
                    if video_ack is None or 0 < (received - video_ack) & 65535 < 32768:
                        video_ack = v = received
                if control:
                    if k in (1, 3, 5):
                        control.feed(k, d[:l])
                    elif k == 2 and getattr(control, "video", False):
                        yield u(d, 10), d[20:l]
                elif k == 2:
                    last = now
                    yield u(d, 10), d[20:l]
                cnt[k] += 1
                sizes[k] += l
                d = d[l:]
        print("packets", cnt, sizes)


def frames(seconds, stop=None, control=None):
    import av

    buf = bytearray()
    codec = av.CodecContext.create("h264", "r")
    interactive = getattr(control, "width", 0) == 2720
    codec.thread_count = 5 if control and not interactive else 2
    codec.thread_type = "AUTO" if control and not interactive else "SLICE"
    prev = None
    magic = b"\0\0\1\xff"
    for seq, dat in stream(seconds, stop, control):
        if prev != None:
            gap = (seq - prev) & 65535
            if gap == 0 or gap > 32768:
                continue
            if gap != 8:
                if control:
                    control.missing += gap // 8 - 1
                buf.clear()
        prev = seq
        buf.extend(dat)
        while len(buf) >= 12:
            i = buf.find(magic)
            if i < 0:
                del buf[:-3]
                break
            if i:
                del buf[:i]
            if len(buf) < 12:
                break
            size = u(buf, 4) + (buf[7] << 16)
            if size > 2500000 or buf[8] != 0x4C:
                del buf[:4]
                continue
            if len(buf) < 12 + size:
                break
            kind = buf[9]
            raw = bytes(buf[12 : 12 + size])
            del buf[: 12 + size]
            if kind == 17:
                try:
                    # AC101 Story sends one complete Annex B access unit per HPI record.
                    # FFmpeg's elementary stream parser would wait for the following frame.
                    packets = (av.Packet(raw),) if interactive else codec.parse(raw)
                    for pkt in packets:
                        if control:
                            control.bits += pkt.size * 8
                        if (
                            control
                            and getattr(control, "packet", None)
                            and control.stage == "running"
                        ):
                            control.packet(pkt)
                        for f in codec.decode(pkt):
                            if f.is_corrupt:
                                continue
                            if not control or control.accept(f, codec.framerate):
                                yield f
                except av.error.InvalidDataError:
                    pass


if __name__ == "__main__":
    n = 0
    for f in frames(5):
        if not n:
            print("decoded", f.width, f.height)
        n += 1
    print("frames", n)
