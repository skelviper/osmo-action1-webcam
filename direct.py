"""Discover an AC101 and associate one WLAN adapter using a temporary profile."""

import asyncio as aio
import ctypes as c
import re
import socket
import subprocess
import time
import uuid
from xml.sax.saxutils import escape

from action import Action, frame, identity, pack
from bleak import BleakClient, BleakScanner
from settings import ADAPTER, TARGET


def matches(name):
    return bool(name) and (
        name == TARGET
        if TARGET
        else bool(re.fullmatch(r"OsmoAction-[0-9a-f]{4,12}", name, re.IGNORECASE))
    )


def ps(query):
    return (
        subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query],
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=12,
            stderr=subprocess.DEVNULL,
        )
        .decode("ascii", "ignore")
        .strip()
    )


def adapters():
    # Use native Wi-Fi rather than matching localized interface names.
    api = c.WinDLL("wlanapi")
    h = c.c_void_p()
    v = c.c_uint()
    if api.WlanOpenHandle(2, None, c.byref(v), c.byref(h)):
        raise RuntimeError("Windows WLAN unavailable")
    try:
        data = c.c_void_p()
        if api.WlanEnumInterfaces(h, None, c.byref(data)):
            raise RuntimeError("Cannot enumerate Wi-Fi")
        try:
            count = c.c_uint.from_address(data.value).value
            for i in range(count):
                addr = data.value + 8 + i * 532
                guid = uuid.UUID(bytes_le=c.string_at(addr, 16))
                name = c.wstring_at(addr + 16)
                if not ADAPTER or ADAPTER.lower() in (name.lower(), str(guid).lower()):
                    yield api, h, guid
        finally:
            api.WlanFreeMemory(data)
    finally:
        api.WlanCloseHandle(h, None)


def connect_wifi(name, key):
    # Credentials stay in memory. Do not log the profile or request a saved connection.
    class Params(c.Structure):
        _fields_ = [
            ("mode", c.c_uint),
            ("profile", c.c_wchar_p),
            ("ssid", c.c_void_p),
            ("bss", c.c_void_p),
            ("type", c.c_uint),
            ("flags", c.c_uint),
        ]

    ssid = escape(name)
    xml = f'<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1"><name>{ssid}</name><SSIDConfig><SSID><name>{ssid}</name></SSID><nonBroadcast>true</nonBroadcast></SSIDConfig><connectionType>ESS</connectionType><connectionMode>manual</connectionMode><MSM><security><authEncryption><authentication>WPA2PSK</authentication><encryption>AES</encryption><useOneX>false</useOneX></authEncryption><sharedKey><keyType>passPhrase</keyType><protected>false</protected><keyMaterial>{escape(key)}</keyMaterial></sharedKey></security></MSM></WLANProfile>'
    params = Params(1, xml, None, None, 1, 1)
    for api, h, adapter in adapters():
        guid = (c.c_ubyte * 16).from_buffer_copy(adapter.bytes_le)
        code = api.WlanConnect(h, c.byref(guid), c.byref(params), None)
        if code:
            raise RuntimeError(f"Windows Wi-Fi error {code}")
        return
    raise RuntimeError("No Wi-Fi adapter. Check OSMO_ADAPTER and the radio switch.")


_cache = ("", 0)


def ip():
    global _cache
    # A stale address from a disconnected interface must not count as a connection.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.2.1", 9004))
            host = s.getsockname()[0]
    except OSError:
        return []
    if not host.startswith("192.168.2.") or host.endswith(".1"):
        _cache = ("", 0)
        return []
    if _cache[0] == host and time.monotonic() - _cache[1] < 8:
        return [host]
    query = (
        "Get-NetIPAddress -IPAddress '"
        + host
        + "' -AddressState Preferred -ErrorAction SilentlyContinue | ForEach-Object { (Get-NetConnectionProfile -InterfaceIndex $_.InterfaceIndex -ErrorAction SilentlyContinue).Name }"
    )
    if any(matches(re.sub(r" \d+$", "", line)) for line in ps(query).splitlines()):
        _cache = (host, time.monotonic())
        return [host]
    return []


async def main(log=print):
    if ip():
        return
    found = {}

    def remember(d, a):
        name = a.local_name or d.name
        if matches(name):
            found[d.address] = (d, name)

    async with BleakScanner(detection_callback=remember):
        for _ in range(26):
            await aio.sleep(0.5)
            if found:
                await aio.sleep(1)
                break
    if not found:
        raise RuntimeError("未发现初代相机，请打开蓝牙并停在拍摄预览")
    if len(found) > 1:
        raise RuntimeError("发现多台相机，请设置 OSMO_CAMERA")
    dev, name = next(iter(found.values()))
    log("已发现相机，出现 OSMO 请求时请接受")
    async with BleakClient(dev, timeout=18) as cl:
        a = Action(cl, lambda _: None)
        try:
            await a.setup()
            await a.ask(
                "link", "02079280400745", pack(identity()) + pack("osmo"), timeout=6
            )
            await aio.sleep(1)
            await a.write(frame(bytes.fromhex("021c5380405310"), bytes(4)))
            await aio.sleep(1)
            ssid = await a.ask("check ssid", "02070780400707", b"")
            if ssid[2:] != name.encode():
                raise RuntimeError("SSID mismatch")
            await aio.sleep(0.5)
            p = await a.ask("Wi-Fi handover", "02070e8040070e", b"")
            if len(p) < 10 or p[0] or len(p) != p[1] + 2:
                raise RuntimeError("Wi-Fi handover unavailable")
            log("正在加入相机热点…")
            for i in range(26):
                if i % 12 == 0:
                    connect_wifi(name, p[2:].decode())
                await aio.sleep(1)
                if ip():
                    return
            raise RuntimeError("未获得相机网络地址，请确认 Wi-Fi 开启")
        finally:
            await a.close()
