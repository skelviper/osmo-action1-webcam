import queue
import threading
import time
from functools import lru_cache

import cv2
import numpy as np

cv2.setNumThreads(3)


@lru_cache(12)
def correction(amount):
    # Subtract the room's midtone cast. Taper at black and at clipped highlights.
    v = np.interp(
        np.arange(256),
        [0, 16, 45, 90, 135, 166, 205, 235, 255],
        [0, 0, 0.18, 0.68, 1, 0.94, 0.56, 0, 0],
    )
    return tuple(np.rint(v * x * amount / 100).astype("uint8") for x in (23, 4))


def adjust(out, amount, sharp):
    h, w = out.shape[0] * 2 // 3, out.shape[1]
    y = out[:h]
    if amount:
        uv = out[h:].reshape(h // 2, w // 2, 2)
        u, v = cv2.split(uv)
        scaled = cv2.resize(y, (w // 2, h // 2), interpolation=cv2.INTER_AREA)
        red, blue = correction(amount)
        cv2.subtract(v, cv2.LUT(scaled, red), dst=v)
        cv2.add(u, cv2.LUT(scaled, blue), dst=u)
        cv2.merge((u, v), dst=uv)
    if sharp:
        low = cv2.GaussianBlur(y, (7, 7), 1.35)
        gain = sharp / 85.0
        cv2.addWeighted(y, 1 + gain, low, -gain, 0, dst=y)
    return out


def paced(source, stop, fps=30, interactive=False):
    # Bound the age of decoded frames even when wireless packets arrive in bursts.
    buf = queue.Queue(2 if interactive else 5 if fps > 30 else 3)
    done = threading.Event()

    def read():
        try:
            for f in source:
                if done.is_set():
                    break
                if buf.full():
                    try:
                        buf.get_nowait()
                    except queue.Empty:
                        pass
                buf.put(f)
        except Exception as e:  # noqa: BLE001 - transfer worker errors to the UI
            if buf.full():
                try:
                    buf.get_nowait()
                except queue.Empty:
                    pass
            buf.put(e)
        finally:
            done.set()

    th = threading.Thread(target=read, daemon=True)
    th.start()
    deadline = None
    try:
        while not done.is_set() or not buf.empty():
            try:
                f = buf.get(timeout=0.1)
            except queue.Empty:
                continue
            if isinstance(f, Exception):
                raise f
            if stop.is_set():
                break
            now = time.perf_counter()
            if interactive:
                if deadline is None or now > deadline + 0.012:
                    deadline = now + 0.006
                if not buf.empty():
                    deadline = now
            elif deadline is None or now > deadline + 0.085:
                deadline = now + 0.036
            if deadline > now:
                if interactive:
                    time.sleep(deadline - now)
                else:
                    stop.wait(deadline - now)
            deadline += 1 / fps
            yield f
    finally:
        if stop.is_set():
            th.join(timeout=11)
        done.set()
