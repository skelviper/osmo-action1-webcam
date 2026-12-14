"""One camera owner shared by the standalone window and local desktop integrations."""

import asyncio
import ctypes
import mmap
import struct
import threading
import time
from contextlib import ExitStack

import pyvirtualcam
from direct import ip
from direct import main as connect
from high import Session, recover
from live import frames
from native_feed import Feed
from quality import adjust, paced
from story import PROFILES, Story, recover_story

MODES = {k: v[:3] for k, v in PROFILES.items()}
MODES.update(low=(1280, 720, 30), rtmp=(1280, 720, 30))
STRIDE = 3840 * 2160 * 3 // 2
LOCK = r"Local\OsmoAction1Webcam.Camera"
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.CreateMutexW.restype = ctypes.c_void_p


class Receiver:
    def __init__(self, share=False, lock=LOCK):
        self.lock = lock
        self.share = share
        self.thread = None
        self.latest = None
        self.output = None
        self.stop = threading.Event()
        self.guard = threading.Lock()
        self.desired = None
        self.settings = (0, 0)
        self.info = {
            "status": "等待连接",
            "mode": "full",
            "fps": 0,
            "kbps": 0,
            "obs": False,
            "live": False,
            "missing": 0,
        }

    def state(self):
        red, sharp = self.settings
        return dict(
            self.info,
            running=self.desired is not None,
            requested=self.desired,
            red=red,
            sharp=sharp,
        )

    def log(self, text):
        self.info["status"] = text

    def set_color(self, red, sharp):
        if not 0 <= red <= 140 or not 0 <= sharp <= 100:
            raise ValueError("Invalid correction levels")
        self.settings = int(red), int(sharp)

    def request(self, mode):
        if mode is not None and mode not in MODES:
            raise ValueError("Unknown mode")
        with self.guard:
            if self.desired == mode:
                return
            self.desired = mode
            self.stop.set()
            if self.thread is None and mode:
                self.thread = threading.Thread(target=self._worker, daemon=True)
                self.thread.start()

    def close(self):
        self.request(None)
        th = self.thread
        if th:
            th.join(timeout=22)

    async def _join(self):
        task = asyncio.create_task(connect(self.log))
        while not self.stop.is_set() and not task.done():
            await asyncio.sleep(0.15)
        if not task.done():
            task.cancel()
        await task

    def _worker(self):
        handle = ctypes.c_void_p(kernel.CreateMutexW(None, False, self.lock))
        if not handle or ctypes.get_last_error() == 183:
            if handle:
                kernel.CloseHandle(handle)
            with self.guard:
                self.desired = self.thread = None
                self.log("相机已被另一接收程序占用，请先关闭它")
            return
        try:
            with ExitStack() as stack:
                self.encoded = None
                if self.share:
                    self.raw = stack.enter_context(
                        mmap.mmap(
                            -1, 32 + 2 * STRIDE, tagname=r"Local\LumaCam.Osmo1.Native2"
                        )
                    )
                    self.encoded = Feed()
                    stack.callback(self.encoded.buf.close)
                while True:
                    with self.guard:
                        mode = self.desired
                        if not mode:
                            break
                        self.stop.clear()
                    self.info.update(
                        mode=mode,
                        live=False,
                        fps=0,
                        kbps=0,
                        missing=0,
                        status="连接中…",
                    )
                    try:
                        self._session(mode)
                    except asyncio.CancelledError:
                        pass
                    except Exception as e:  # noqa: BLE001 - transfer worker errors to the UI
                        if not self.stop.is_set():
                            self.log(
                                (
                                    str(e)
                                    if isinstance(e, RuntimeError)
                                    else type(e).__name__
                                )
                                + " · 正在重试"
                            )
                    finally:
                        self.latest = None
                        self.info.update(live=False, obs=False, fps=0, kbps=0)
                        if self.encoded:
                            self.raw[:16] = bytes(16)
                            self.encoded.reset()
                    self.stop.wait(3)
        finally:
            kernel.CloseHandle(handle)
            with self.guard:
                self.thread = None
                if self.desired and self.stop.is_set():
                    self.thread = threading.Thread(target=self._worker, daemon=True)
                    self.thread.start()
                else:
                    self.desired = None
                    self.log("已停止")

    def _session(self, mode):
        if not ip():
            self.log("正在查找相机，请打开蓝牙和 Wi-Fi")
            asyncio.run(self._join())
        if self.stop.is_set():
            return
        recover(self.stop, self.log)
        recover_story(self.stop, self.log)
        if self.stop.is_set():
            return
        w, h, fps = MODES[mode]
        native = mode in PROFILES
        self.log("正在接收画面…")
        session = (
            Story(mode, self.stop, self.log)
            if native
            else Session(self.stop, self.log)
            if mode == "rtmp"
            else None
        )
        if native and self.encoded:
            session.packet = lambda pkt: self.encoded.write(
                pkt, w, h, fps, any(self.settings)
            )
        source = session.frames() if session else frames(0, self.stop)
        count = number = 0
        with ExitStack() as stack:
            try:
                cam = stack.enter_context(
                    pyvirtualcam.Camera(
                        width=w,
                        height=h,
                        fps=fps,
                        fmt=pyvirtualcam.PixelFormat.NV12,
                        backend="obs",
                    )
                )
                self.info["obs"] = True
            except (RuntimeError, OSError):
                cam = None
            stream = paced(
                source, self.stop, 59.94 if fps == 60 else 29.97, interactive=w == 2720
            )
            try:
                for frame in stream:
                    if self.stop.is_set():
                        break
                    out = adjust(
                        frame if mode == "rtmp" else frame.to_ndarray(format="nv12"),
                        *self.settings,
                    )
                    if out.shape != (h * 3 // 2, w):
                        continue
                    number += 1
                    if self.encoded:
                        at = 32 + (number & 1) * STRIDE
                        self.raw[at : at + out.nbytes] = memoryview(out).cast("B")
                        struct.pack_into(
                            "<QQIIII",
                            self.raw,
                            0,
                            number,
                            time.monotonic_ns(),
                            w,
                            h,
                            fps,
                            1 if native else 6,
                        )
                    self.latest = (number, w, h, out)
                    if cam:
                        result = out if self.output is None else self.output(out, w, h)
                        if result is not None:
                            cam.send(result)
                    now = time.perf_counter()
                    if number == 1:
                        self.info.update(
                            live=True, status=f"{w} × {h}", width=w, height=h
                        )
                        t = now
                    else:
                        count += 1
                    if now - t >= 1:
                        self.info.update(
                            fps=round(count / (now - t), 1),
                            kbps=session.kbps if session else 0,
                            missing=session.missing if native else 0,
                        )
                        count = 0
                        t = now
            finally:
                if not self.stop.is_set():
                    self.stop.set()
                    stream.close()
                    self.stop.clear()
                else:
                    stream.close()
