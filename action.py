"""Osmo Action 1 BLE client. Based on KonradIT/osmosis support-osmo-action-1
(MIT, Konrad Iturbe), dimadesu/dji-remote and xaionaro-go/djictl."""

import asyncio as aio
import struct
import time
import uuid

from bleak.uuids import normalize_uuid_16
from settings import STATE


def crc(data, init=0x3692, poly=0x8408):
    v = init
    for b in data:
        v ^= b
        for i in range(8):
            v = (v >> 1) ^ (poly if v & 1 else 0)
    return v


def frame(fields, data):
    head = bytes([85, 13 + len(data), 4])
    raw = head + bytes([crc(head, 0x77, 0x8C)]) + fields + data
    return raw + struct.pack("<H", crc(raw))


def pack(s):
    data = s.encode()
    return bytes([len(data)]) + data


def identity():
    p = STATE / "client.id"
    if not p.exists():
        p.write_text(uuid.uuid4().hex)
    return p.read_text().strip()


class Action:
    def __init__(self, cl, log=print):
        self.cl, self.log = cl, log
        self.rx = {}
        self.lock = aio.Lock()
        self.replies = aio.Queue()
        self.paired = aio.Event()
        self.tx = cl.services.get_characteristic(normalize_uuid_16(0xFFF5))
        self.pending = set()

    def run(self, coro):
        task = aio.create_task(coro)
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    async def write(self, b):
        async with self.lock:
            n = self.tx.max_write_without_response_size
            for off in range(0, len(b), n):
                await self.cl.write_gatt_char(
                    self.tx,
                    b[off : off + n],
                    response="write-without-response" not in self.tx.properties,
                )

    def receive(self, char, chunk):
        b = self.rx.setdefault(char.uuid, bytearray())
        if (
            len(chunk) >= 13
            and chunk[0] == 85
            and len(chunk) == chunk[1]
            and crc(chunk) == 0
        ):
            b = bytearray()
        b.extend(chunk)
        while len(b) >= 4:
            if b[0] != 85 or b[1] < 13 or b[2] != 4 or crc(b[:3], 0x77, 0x8C) != b[3]:
                del b[0]
                continue
            if len(b) < b[1]:
                break
            f = bytes(b[: b[1]])
            del b[: len(f)]
            if crc(f) != 0:
                continue
            cmd = f[9:11]
            data = f[11:-2]
            if cmd == b"\x07\x46" and data[:1] == b"\1":
                self.paired.set()
            if f[8] == 0x40:
                if cmd == b"\x00\x81":
                    data = (
                        b"\x00APP"
                        + bytes(37)
                        + b"\x02"
                        + bytes(8)
                        + b"\x02\x08"
                        + bytes(10)
                    )
                self.run(self.write(frame(f[5:3:-1] + f[6:8] + b"\xc0" + cmd, data)))
            elif f[8] & 128 and cmd != b"\x00\x2b":
                self.replies.put_nowait((cmd, data))

    async def ping(self):
        while self.cl.is_connected:
            await aio.sleep(0.8)
            await self.write(frame(bytes.fromhex("02f02b8040002b"), b"\x01\x01"))

    async def setup(self):
        if not self.tx:
            raise RuntimeError("相机未提供 DJI 控制通道")
        arm = self.cl.services.get_characteristic(normalize_uuid_16(0xFFF4))
        for ch in (arm, self.tx):
            if ch and set(ch.properties) & {"notify", "indicate"}:
                await self.cl.start_notify(ch, self.receive)
        if arm and set(arm.properties) & {"write", "write-without-response"}:
            await self.cl.write_gatt_char(
                arm, b"\x01\x00", response="write" in arm.properties
            )
        await self.write(frame(bytes.fromhex("02f02b8040002b"), b"\x04\x00"))
        self.run(self.ping())
        await aio.sleep(0.17)

    async def close(self):
        for task in list(self.pending):
            task.cancel()
        await aio.gather(*self.pending, return_exceptions=True)

    async def ask(self, label, fields, payload, timeout=3, retries=2):
        fields = bytes.fromhex(fields)
        cmd = fields[-2:]
        self.log(label)
        for _ in range(retries):
            if not self.cl.is_connected:
                raise RuntimeError("蓝牙连接中断")
            while not self.replies.empty():
                self.replies.get_nowait()
            await self.write(frame(fields, payload))
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                try:
                    key, val = await aio.wait_for(
                        self.replies.get(), max(0.01, end - time.monotonic())
                    )
                except TimeoutError:
                    break
                if key == cmd:
                    if val and val[0]:
                        raise RuntimeError(f"{label}，相机返回 {val[0]:02x}")
                    return val
        raise TimeoutError(label + "，相机未响应")
