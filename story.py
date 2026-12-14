"""AC101 live main encoder. No SD copy, no muxer on the host."""

import struct

from action import crc
from live import frames, ip, stream, u
from settings import STATE

CMD = (2, 0x8C)
PUSH = (2, 0x8D)
GET = b"\x01\x03"
STOP = b"\x01\x00"
START = b"\x01\x01"
DEFAULT = bytes.fromhex("0a 03 c8 00 01 28 1e 00 00")
MARK = STATE / "story.pending"
# Width, height, nominal FPS, camera format, target kbit/s. Verify actual SPS before publishing.
PROFILES = {
    "full": (1920, 1080, 60, 10, 18000),
    "film": (3840, 2160, 30, 16, 20000),
    "light": (1920, 1080, 30, 10, 12000),
    "wide": (2720, 1530, 60, 31, 20000),
    "wide26": (2720, 1530, 60, 31, 26000),
    "wide30": (2720, 1530, 60, 31, 30000),
    "wide32": (2720, 1530, 60, 31, 32000),
    "wide60": (2720, 1530, 60, 31, 60000),
    "quad": (2720, 1530, 60, 31, 40000),
}


def options(key):
    _, _, fps, fmt, kbps = PROFILES[key]
    # Enable the 1 Hz status query with a 7.5 second connection timeout.
    # The final two bytes disable the SD copy and reserved options.
    return struct.pack(
        "<BBH5B", fmt, 6 if fps == 60 else 3, kbps // 100, 2, 21, 75, 0, 0
    )


def configure(p):
    if len(p) != 9 or p[7:] != bytes(2) or p[4] not in (1, 2):
        raise ValueError("存卡或编码设置不符合要求")
    return b"\x01\x02" + p


class Story:
    preview = True
    ready = False
    video = True

    def __init__(self, key, stop, log=print, cleanup=False):
        self.host = next(addr for addr in ip() if addr != "192.168.2.1")
        self.stop, self.log, self.cleanup = stop, log, cleanup
        self.key = key
        self.width, self.height, self.fps, *_ = PROFILES[key]
        self.request = options(key)
        self.stage = "check"
        self.t0 = self.now = 0
        self.last_info = self.last_push = self.last_frame = -100
        self.parts = {}
        self.seen = set()
        self.live = self.read = self.free = None
        self.attempted = self.unsafe = False
        self.bits = self.missing = self.kbps = self.count = 0
        self.failure = None
        self.last_report = 0
        self.pending = None
        self.other = set()

    def feed(self, k, d):
        seq = u(d, 4)
        last, tail = self.parts.get(k, (-100, b""))
        b = (tail if (last + 8) & 65535 == seq else b"") + d[20 if k in (3, 5) else 8 :]
        while len(b) >= 4:
            if b[0] != 85 or b[2] & 252 != 4 or crc(b[:3], 119, 140) != b[3]:
                b = b[1:]
                continue
            size = u(b, 1) & 1023
            if size < 13:
                b = b[1:]
                continue
            if len(b) < size:
                break
            if crc(b[:size]):
                b = b[1:]
                continue
            msg, b = b[:size], b[size:]
            cmd = tuple(msg[9:11])
            p = msg[11:-2]
            if cmd == (2, 128) and len(p) >= 31:
                self.last_info = self.now
                self.unsafe |= bool(p[0] & 128 or u(p, 29))
                self.free = int.from_bytes(p[9:13], "little")
            elif cmd == (2, 0x8E) and p[:5] == b"\0\0\1\x1c\0" and len(p) >= 14:
                self.live = (p[7] & 7) == 0
            elif cmd == CMD and len(p) == 11 and p[0] == 0:
                self.read = p[1:]
            elif cmd == PUSH and msg[8] == 32 and self.stage in ("start", "running"):
                if p == b"\1\1" + self.request:
                    self.last_push = self.now
                    if not self.stop.is_set() and not self.unsafe:
                        self.send(PUSH, b"\0", reply=msg)
                else:
                    self.unsafe = True
        self.parts[k] = (seq, b)

    def enter(self, stage):
        self.stage = stage
        self.seen.clear()
        self.t0 = self.now
        self.read = None

    def once(self, t, value=GET, cmd=CMD):
        if self.now - self.t0 >= t and t not in self.seen:
            self.seen.add(t)
            self.send(cmd, value)

    def finish(self, reason=None):
        self.failure = reason
        if self.stage == "check":
            return False
        self.enter("stop")
        if self.attempted:
            self.once(0, STOP)
        return True

    def tick(self, now, send):
        self.now, self.send = now, send
        t = now - self.t0
        if self.stage == "stop":
            self.once(0.5)
            self.once(1.3)
            self.once(2.6)
            if self.read == b"\0" + self.request:
                self.enter("restore")
                self.once(0, configure(DEFAULT))
            elif self.read == b"\0" + DEFAULT:
                MARK.unlink(missing_ok=True)
                return False
            elif (
                self.attempted
                and t >= 3.3
                and self.read in (None, b"\1" + self.request)
            ):
                self.once(3.3, STOP)
            self.once(4.2)
            self.once(5.3)
            if t > 6:
                self.failure = "主码流未确认停止，等待相机自动退出"
                return False
            return True
        if self.stage == "restore":
            self.once(0.38)
            if self.read == b"\0" + DEFAULT:
                MARK.unlink(missing_ok=True)
                self.log(
                    f"主码流已停止并恢复参数，剩余空间 {self.free} MB，录像标志 {self.unsafe}"
                )
                return False
            if t > 1 and self.read in (None, b"\0" + self.request):
                self.once(1, configure(DEFAULT))
            self.once(1.5)
            if t > 2.6:
                self.failure = "无法确认原参数已恢复"
                return False
            return True
        if self.stop.is_set():
            return self.finish()
        if self.unsafe or self.live:
            return self.finish("相机正在工作或收到异常存卡状态")
        if self.stage == "check":
            for delay in (0.65, 1.65, 2.7):
                self.once(delay)
                self.once(delay + 0.23, bytes((0, 1, 28, 0)), (2, 0x8E))
            if self.live is None or self.read is None or now - self.last_info > 1.2:
                if t > 4:
                    return self.finish("无法确认相机状态")
                return True
            if self.cleanup:
                if self.read == b"\0" + DEFAULT:
                    MARK.unlink(missing_ok=True)
                    return False
                # On a power cycle AC101 may keep only the encoder and bitrate.
                # Only match a stopped session with our own pending parameters.
                reset = b"\0" + DEFAULT[:2] + self.request[2:5] + DEFAULT[5:]
                if (
                    self.read == reset
                    and MARK.exists()
                    and MARK.read_text(encoding="ascii") == self.request.hex()
                ):
                    self.log("已确认断开后主码流为空闲，恢复上次连接保留的编码参数")
                    self.enter("restore")
                    self.once(0, configure(DEFAULT))
                    return True
                if self.read[1:] != self.request:
                    return self.finish("其他主码流配置正在使用")
                self.attempted = bool(self.read[0])
                self.enter("cleanup")
                return self.finish()
            if self.read != b"\0" + DEFAULT or MARK.exists():
                return self.finish("主码流已有设置")
            MARK.write_text(self.request.hex(), encoding="ascii")
            self.enter("configure")
            self.once(0, configure(self.request))
        elif self.stage == "configure":
            self.once(0.42)
            self.once(1.1)
            if self.read == b"\0" + self.request and now - self.last_info < 1.2:
                self.enter("start")
                self.attempted = True
                self.once(0, START)
                self.log(
                    f"已确认关闭存卡，主码流 {self.width}×{self.height}，目标 {PROFILES[self.key][4] / 1000:g} Mbps，剩余空间 {self.free} MB"
                )
            elif t > 2.2:
                return self.finish("未读回关闭存卡设置，取消启动")
        elif self.stage == "start":
            self.once(0.9)
            self.once(2)
            self.once(3.3)
            if self.read == b"\1" + self.request:
                self.enter("running")
                self.last_frame = self.last_push = self.last_report = now
                self.bits = 0
            elif t > 5:
                return self.finish("未确认主码流启动")
        elif self.stage == "running":
            if now - self.last_frame > 4:
                return self.finish("未收到目标分辨率的视频")
            if now - self.last_info > 5 or now - self.last_push > 5:
                return self.finish("未收到相机状态")
            if now - self.last_report >= 3:
                self.kbps = round(self.bits / 1000 / (now - self.last_report))
                self.bits = 0
                self.last_report = now
        return True

    def accept(self, f, rate):
        if self.stage != "running":
            return False
        if (f.width, f.height) != (self.width, self.height):
            if (f.width, f.height) not in self.other:
                self.log(f"切换中收到 {f.width}×{f.height}")
                self.other.add((f.width, f.height))
            return False
        if not self.count:
            self.log(
                f"原生 H.264 {f.width}×{f.height}，帧率 {rate}，矩阵 {f.colorspace} 范围 {f.color_range}"
            )
        self.last_frame = self.now
        self.count += 1
        return True

    def frames(self):
        yield from frames(0, control=self)
        if self.failure:
            raise RuntimeError(self.failure)


def recover_story(stop, log):
    if not MARK.exists():
        return
    value = MARK.read_text(encoding="ascii")
    key = next((k for k in PROFILES if options(k).hex() == value), None)
    if not key:
        raise RuntimeError("有未确认的主码流设置")
    session = Story(key, stop, log, cleanup=True)
    for _ in stream(0, control=session):
        pass
    if session.failure:
        raise RuntimeError(session.failure)
