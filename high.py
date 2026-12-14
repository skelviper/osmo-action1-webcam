"""AC101 stock live mode with SD copy disabled and local RTMP video only."""

import mmap
import struct
import subprocess
import sys
import time
import uuid
from pathlib import Path

import numpy as np
from action import crc
from live import ip, stream, u
from settings import STATE

SIZE = 1280 * 720 * 3 // 2
OPTION = (2, 0x8E)
PENDING = STATE / "stream.pending"


class Session:
    def __init__(self, stop, log):
        self.stop = stop
        self.log = log
        self.host = next(addr for addr in ip() if addr != "192.168.2.1")
        self.target = f"rtmp://{self.host}:1935/live/osmo".encode() + b"\0"
        self.parts = {}
        self.old = self.settings = self.active = self.recording = None
        self.attempted = False
        self.sent = set()
        self.seq = self.kbps = 0
        self.next_ap = 14.0
        self.next_stats = 6.0
        self.last_ap = 0
        self.last_live = 0
        self.ready = False
        self.preview = True
        self.end = None
        self.failure = None

    def feed(self, k, d):
        seq = u(d, 4)
        prev, tail = self.parts.get(k, (-100, b""))
        b = (tail if (prev + 8) & 65535 == seq else b"") + d[20 if k in (3, 5) else 8 :]
        while len(b) > 3:
            if b[0] != 85 or b[2] & 252 != 4 or crc(b[:3], 119, 140) != b[3]:
                b = b[1:]
                continue
            size = u(b, 1) & 1023
            if size < 13:
                b = b[1:]
                continue
            if len(b) < size:
                break
            if crc(b[:size]) != 0:
                b = b[1:]
                continue
            msg, b = b[:size], b[size:]
            cmd = tuple(msg[9:11])
            p = msg[11:-2]
            if cmd == (2, 128) and len(p) >= 31:
                self.recording = bool(p[0] & 128 or u(p, 29))
            elif cmd == (7, 0x25) and p[:1] == b"\0":
                self.last_ap = self.now
            elif cmd == OPTION:
                if p[:5] == b"\0\0\1\x1b\0" and len(p) >= 45:
                    self.settings = p[6:]
                elif p[:5] == b"\0\0\1\x1c\0" and len(p) >= 14:
                    self.active = (p[7] & 7) == 0
                    if self.active:
                        self.last_live = self.now
        self.parts[k] = (seq, b)

    def option(self, key, value):
        if key not in self.sent:
            self.sent.add(key)
            self.send(OPTION, value)

    def get(self, key, idx):
        self.option(key, bytes((0, 1, idx, 0)))

    def configure(self, key, kbps, flags, url):
        if flags & 1 or url not in (self.target, b"\0"):
            raise ValueError("not a local video-only configuration")
        v = struct.pack("<BHB5xH", 1, kbps, flags, len(url)) + url
        self.option(key, bytes((1, 1, 25, 0, len(v))) + v)

    def finish(self, message=None):
        if self.end is None:
            self.end = self.now
            self.failure = message
            self.active = None if self.attempted else False
            self.settings = None
        self.ready = False
        self.preview = True
        if not self.old:
            return False
        elapsed = self.now - self.end
        if self.attempted and self.active is not False:
            for i in range(2):
                if elapsed >= i * 1.9:
                    self.option(("stop", i), bytes.fromhex("01 01 1a 00 01 00"))
                if elapsed >= i * 1.9 + 1.1:
                    self.get(("off", i), 28)
        elif self.active is False:
            if not hasattr(self, "restore_time"):
                self.restore_time = self.now
            elapsed_restore = self.now - self.restore_time
            if self.settings and self.settings[32:] == self.old[32:]:
                PENDING.unlink(missing_ok=True)
                self.log("已停止本地推流，原直播参数已恢复")
                return False
            for i in range(2):
                if elapsed_restore >= i * 0.9:
                    self.configure(
                        ("restore", i), u(self.old, 33), self.old[35], self.old[38:]
                    )
                if elapsed_restore >= i * 0.9 + 0.4:
                    self.get(("verify", i), 27)
        if elapsed > 5:
            self.log("未收到相机停止或参数恢复确认")
            self.failure = "未能确认相机状态，请检查相机的直播图标"
            return False
        return True

    def tick(self, now, send):
        self.now = now
        self.send = send
        if self.stop.is_set() or self.end is not None:
            return self.finish()
        if self.proc.poll() is not None:
            return self.finish("本地接收中断")
        self.preview = now < 0.6
        if not self.old:
            if now >= 0.6:
                self.get("read", 27)
            if now >= 1:
                self.get("state", 28)
            if now < 1.6:
                return True
            if self.settings is None or self.active is None or self.recording is None:
                if now > 3:
                    return self.finish("相机状态读取超时")
                return True
            data = self.settings
            if (
                self.active
                or self.recording
                or data[32] != 3
                or data[35] & 1
                or data[38:] != b"\0"
            ):
                return self.finish("相机正在使用，或已有直播配置")
            if not self.mem[24]:
                if now > 3:
                    return self.finish("本地接收未就绪")
                return True
            if PENDING.exists():
                return self.finish("上次推流状态待核实")
            PENDING.write_text(f"{self.host} {u(data, 33)}", encoding="ascii")
            self.old = data
            self.settings = None
            self.config_time = now
            self.configure("local", 6000, data[35], self.target)
        if not self.attempted:
            elapsed = now - self.config_time
            if elapsed >= 0.4:
                self.get("verify_local", 27)
            if elapsed < 1.1:
                return True
            data = self.settings
            if (
                not data
                or data[38:] != self.target
                or data[35] & 1
                or u(data, 33) != 6000
                or self.recording is not False
            ):
                return self.finish("无法确认本地推流及关闭存卡")
            self.attempted = True
            self.active = None
            self.started = now
            self.option("start", bytes.fromhex("01 01 1a 00 01 01"))
            self.log("本地推流已请求，已读回确认关闭存卡")
        if self.recording:
            return self.finish("相机正在录像")
        if now >= self.next_stats:
            send(OPTION, bytes((0, 1, 28, 0)))
            self.next_stats += 10
        if self.active is False or now - max(self.started, self.last_live) > 22:
            return self.finish("没有收到直播状态")
        if now >= self.next_ap:
            # Keep the existing AP active without starting a second preview.
            self.send((7, 0x25), b"\1")
            self.next_ap = now + 20
        if now - self.last_ap > 40:
            return self.finish("无线连接未确认")
        seq, stamp, self.kbps = struct.unpack_from("<QQQ", self.mem)
        if (seq and time.monotonic_ns() - stamp > 5_000_000_000) or (
            not seq and now - self.started > 10
        ):
            return self.finish("接收画面超时")
        self.ready = seq != self.seq
        self.seq = seq
        return True

    def frames(self):
        tag = "Local\\OsmoAC101.video." + uuid.uuid4().hex
        path = Path(__file__).with_name("hq_rx.py")
        python = Path(sys.executable).with_name("python.exe")
        with mmap.mmap(-1, 32 + 2 * SIZE, tagname=tag) as self.mem:
            self.proc = subprocess.Popen(
                [str(python), "-X", "utf8", str(path), self.host, tag],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                for _ in stream(0, control=self):
                    pos = 32 + (self.seq & 1) * SIZE
                    yield (
                        np.frombuffer(self.mem[pos : pos + SIZE], np.uint8)
                        .copy()
                        .reshape(1080, 1280)
                    )
            finally:
                self.proc.stdin.close()
                try:
                    self.proc.wait(1)
                except subprocess.TimeoutExpired:
                    self.proc.terminate()
                    self.proc.wait(1)
        if self.failure:
            raise RuntimeError(self.failure)


class Recovery(Session):
    """Restore only the previously empty destination this program replaced."""

    def tick(self, now, send):
        self.now = now
        self.send = send
        if self.end is not None:
            return self.finish()
        if self.stop.is_set():
            return False
        if now >= 0.4:
            self.get("read", 27)
        if now >= 0.8:
            self.get("state", 28)
        if self.active is None or self.settings is None or self.recording is None:
            if now >= 1.6:
                self.get("retry_read", 27)
            if now >= 2:
                self.get("retry_status", 28)
            return now < 3
        data = self.settings
        if self.recording:
            return False
        if data[38:] == b"\0" and self.active is False:
            PENDING.unlink(missing_ok=True)
            self.log("重新连接后已确认未直播，地址为空")
            return False
        if data[38:] != self.pending_url or data[35] & 1 or u(data, 33) != 6000:
            self.log("相机直播配置已变更，跳过恢复")
            PENDING.unlink(missing_ok=True)
            return False
        self.old = (
            data[:32] + struct.pack("<BHBH", 3, self.orig_rate, data[35], 1) + b"\0"
        )
        self.attempted = self.active
        return self.finish()


def recover(stop, log):
    if not PENDING.exists():
        return
    host, rate = PENDING.read_text(encoding="ascii").split()
    recovery = Recovery(stop, log)
    recovery.pending_url = f"rtmp://{host}:1935/live/osmo".encode() + b"\0"
    recovery.orig_rate = int(rate)
    for _ in stream(10, control=recovery):
        pass
