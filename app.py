"""Windows preview and OBS Virtual Camera. Run with python app.py."""

import ctypes
import tkinter as tk
from tkinter import ttk

import cv2
from PIL import Image, ImageTk
from receiver import Receiver
from story import PROFILES


def main():
    ctypes.windll.user32.SetProcessDPIAware()
    app = tk.Tk()
    app.title("Osmo Action 1 · Wi-Fi webcam")
    app.configure(bg="#f0f3f5")
    rx = Receiver()
    presets = {
        "1080p 60": "full",
        "1080p 30": "light",
        "2.7K 60": "wide26",
        "4K 30": "film",
        "720p Preview": "low",
        "720p RTMP": "rtmp",
    }
    rates = {
        str(PROFILES[k][-1] // 1000): k
        for k in ("wide", "wide26", "wide30", "wide32", "quad", "wide60")
    }
    top = ttk.Frame(app, padding=12)
    top.pack(fill="x")
    ttk.Label(top, text="Osmo Action 1", font=("Segoe UI", 14, "bold")).pack(
        side="left"
    )
    profile = ttk.Combobox(top, state="readonly", values=list(presets), width=16)
    profile.current(0)
    profile.pack(side="left", padx=(24, 12))
    rate = ttk.Combobox(top, state="disabled", values=list(rates), width=5)
    rate.set("26")
    rate.pack(side="left")
    ttk.Label(top, text=" Mbps · 2.7K").pack(side="left")
    size = min(
        1120,
        max(
            640,
            int(
                min(
                    app.winfo_screenwidth() * 0.85,
                    (app.winfo_screenheight() - 240) * 16 / 9,
                )
            ),
        ),
    )
    canvas = tk.Canvas(
        app, width=size, height=size * 9 // 16, bg="#13212d", highlightthickness=0
    )
    canvas.pack()
    shot = canvas.create_image(0, 0, anchor="nw")
    status = tk.StringVar(value="Ready")
    ttk.Label(app, textvariable=status, padding=10, wraplength=size - 18).pack(fill="x")
    bar = ttk.Frame(app, padding=10)
    bar.pack(fill="x")
    red, sharp = tk.IntVar(), tk.IntVar()

    def tune(*args):
        rx.set_color(red.get(), sharp.get())

    for caption, v, maxval in [
        ("去红 · Red", red, 140),
        ("锐化 · Sharpness", sharp, 100),
    ]:
        ttk.Label(bar, text=caption).pack(side="left")
        v.trace_add("write", tune)
        ttk.Scale(bar, variable=v, to=maxval, length=size // 6).pack(
            side="left", padx=8
        )

    def color(r, s):
        red.set(r)
        sharp.set(s)

    ttk.Button(bar, text="Original", command=lambda: color(0, 0)).pack(side="right")
    ttk.Button(bar, text="Indoor", command=lambda: color(96, 52)).pack(
        side="right", padx=6
    )

    def mode():
        return (
            rates[rate.get()] if profile.get() == "2.7K 60" else presets[profile.get()]
        )

    def switch(event):
        rate.configure(state="readonly" if profile.get() == "2.7K 60" else "disabled")
        if rx.desired:
            rx.request(mode())

    for control in (profile, rate):
        control.bind("<<ComboboxSelected>>", switch)

    def toggle():
        rx.request(None if rx.desired else mode())

    button = ttk.Button(top, text="Connect", command=toggle)
    button.pack(side="right")
    closing = False

    def close():
        nonlocal closing
        closing = True
        button.configure(state="disabled")
        rx.request(None)

    def poll():
        if closing and not rx.thread:
            app.destroy()
            return
        state = rx.state()
        button.configure(text="Stop" if rx.desired else "Connect")
        line = "Stopping…" if closing else state["status"]
        if state["live"]:
            line += (
                f"   ·   {state['fps']:.1f} fps   ·   {state['kbps'] / 1000:.1f} Mbps   ·   "
                + ("OBS Virtual Camera" if state["obs"] else "Preview only")
            )
        status.set(line)
        latest = rx.latest
        if latest and app.state() != "iconic":
            _, w, h, nv = latest
            y = cv2.resize(nv[:h], (size, size * 9 // 16))
            uv = cv2.resize(
                nv[h:].reshape(h // 2, w // 2, 2), (size // 2, size * 9 // 32)
            )
            if y.shape[0] % 2 or y.shape[1] % 2:
                y = y[: uv.shape[0] * 2, : uv.shape[1] * 2]
            rgb = cv2.cvtColorTwoPlane(y, uv, cv2.COLOR_YUV2RGB_NV12)
            canvas.photo = ImageTk.PhotoImage(Image.fromarray(rgb))
            canvas.itemconfigure(shot, image=canvas.photo)
        elif not latest:
            canvas.itemconfigure(shot, image="")
        app.after(32, poll)

    app.protocol("WM_DELETE_WINDOW", close)
    poll()
    app.mainloop()


if __name__ == "__main__":
    main()
