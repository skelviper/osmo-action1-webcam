"""Local-only AC101 RTMP receiver. Publish video frames in RAM. No file muxer."""

import mmap
import os
import select
import socket
import struct
import sys
import threading
import time

import av

SIZE = 1280 * 720 * 3 // 2


def watch():
    # Stop even if the desktop program exits unexpectedly.
    sys.stdin.buffer.read(1)
    os._exit(0)


def relay(server, port):
    with server:
        server.settimeout(12)
        client, peer = server.accept()
        with client:
            if peer[0] != "192.168.2.1":
                return
            with socket.create_connection(("127.0.0.1", port), timeout=3) as dec:
                for s in (dec, client):
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    s.settimeout(4)
                while True:
                    readable, _, _ = select.select([client, dec], [], [], 8)
                    if not readable:
                        return
                    for s in readable:
                        data = s.recv(65536)
                        if not data:
                            return
                        (dec if s is client else client).sendall(data)


def receive(host, tag):
    if not host.startswith("192.168.2.") or host == "192.168.2.1":
        return
    threading.Thread(target=watch, daemon=True).start()
    with mmap.mmap(-1, 32 + 2 * SIZE, tagname=tag) as frames:
        server = socket.socket()
        server.bind((host, 1935))
        server.listen(1)
        with socket.socket() as res:
            res.bind(("127.0.0.1", 0))
            port = res.getsockname()[1]
        threading.Thread(target=relay, args=(server, port), daemon=True).start()
        frames[24] = 1
        opts = {
            "listen": "1",
            "rtmp_listen": "1",
            "analyzeduration": "100000",
            "probesize": "65536",
            "tcp_nodelay": "1",
        }
        with av.open(
            f"rtmp://127.0.0.1:{port}/live/osmo",
            mode="r",
            format="flv",
            options=opts,
            timeout=(14, 7),
        ) as src:
            start = time.monotonic()
            seq = nbits = kbps = 0
            for packet in src.demux(video=0):
                try:
                    decoded = packet.decode()
                except av.error.InvalidDataError:
                    continue  # Wait for first IDR.
                nbits += 8 * packet.size
                for frame in decoded:
                    if frame.is_corrupt:
                        continue
                    if (frame.width, frame.height) != (1280, 720):
                        return
                    now = time.monotonic()
                    if not seq:
                        start = now
                        nbits = 0
                    elif now - start >= 3:
                        kbps = round(nbits / 1000 / (now - start))
                        nbits = 0
                        start = now
                    seq += 1
                    pos = 32 + (seq & 1) * SIZE
                    pixels = frame.to_ndarray(format="nv12")
                    frames[pos : pos + SIZE] = memoryview(pixels).cast("B")
                    struct.pack_into("<QQQ", frames, 0, seq, time.monotonic_ns(), kbps)


if __name__ == "__main__":
    receive(*sys.argv[1:])
