# Osmo Action 1 Webcam for Windows

Use the original **DJI Osmo Action (AC101, 2019)** as a wireless webcam on Windows. This unofficial receiver uses the stock camera firmware. Bluetooth initiates pairing. The PC joins the camera's Wi-Fi access point and receives H.264 directly. Preview locally or select **OBS Virtual Camera** in another app. No phone, firmware patch, video upload or continuous card recording is needed.

[中文使用指南](#中文使用指南) · [How it works](#how-it-works) · [Troubleshooting](#troubleshooting)

## Quick start

1. Use a 64-bit Windows 11 PC with Bluetooth LE, Wi-Fi and [64-bit Python 3.12](https://www.python.org/downloads/windows/) including the launcher and Tk. Install [OBS Studio](https://obsproject.com/) with its Windows virtual camera driver for meeting apps. Leave OBS's own virtual camera stopped.
2. Download the repository ZIP and extract it to a writable folder. Double-click **start.cmd**. The first run needs internet to install pinned wheels in a local virtual environment. A wired internet connection is helpful because the camera uses your PC's Wi-Fi adapter.
3. Turn on the first-generation Action, detach DJI Mimo, and leave it at the shooting preview. If using USB power, cancel the computer/file-transfer prompt. Turn on Windows Bluetooth and Wi-Fi.
4. Click **Connect**. Accept the OSMO prompt on the camera if shown. Once video appears, select **OBS Virtual Camera** as the video source. Select a separate microphone. The small window is a preview. Stop before powering off so the camera can restore its settings.

Manual installation from a terminal in the extracted directory also works.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

## Tested modes

One original AC101 with stock firmware 01.10.00.40 was used during development. The table lists camera requests, not guaranteed application frame rates. 60 and 30 are nominal. The video header can report 59.94 or 29.97. These observations may vary with radio conditions, camera firmware and cooling.

| Mode | Encoded size | Target | Notes |
|---|---|---|---|
| 1080p60 | 1920 × 1080 | 18 Mbps | Default. About 60 fps received in testing |
| 1080p30 | 1920 × 1080 | 12 Mbps | Lower throughput |
| 2.7K60 | 2720 × 1530 | 20 / 26 / 30 / 32 / 40 / 60 Mbps | Start at 20 or 26 on 5 GHz. 60 Mbps yielded only about 30 fps in a short run |
| 4K30 | 3840 × 2160 | 20 Mbps | More CPU and memory required |
| 720p Preview | 1280 × 720 | Camera-controlled | Basic preview |
| 720p RTMP | 1280 × 720 | 6 Mbps | Experimental. Higher delay. Requires local TCP 1935 |

## How it works

- `direct.py` discovers a first-generation device, checks its advertised name against the returned SSID, and uses a temporary Windows WLAN profile. For a camera with a custom name or multiple nearby units set `OSMO_CAMERA` to the exact advertised name before launching. `OSMO_ADAPTER` optionally selects the Wi-Fi adapter by description or GUID.
- `live.py` receives video and camera status over the camera's private network. `192.168.2.1` is the camera endpoint. It unwraps SWUDP and HPI records and passes Annex B video to PyAV.
- `story.py` requests the main encoder in stock Story mode. It checks idle status, reads back the SD-copy flag before starting, checks the actual decoded dimensions and restores known settings on stop. If interrupted, keep the same camera paired until recovery finishes. Existing unrelated configurations are not overwritten.
- `receiver.py` owns the stream. `app.py` provides the window. Optional red reduction and sharpening start at zero. The standalone application does not need LumaCam. The optional in-memory interface is for local integrations.
- Runtime state, including a generated app identity and pending recovery files, lives under `%LOCALAPPDATA%\OsmoAction1Webcam`. Do not publish that directory. Do not switch cameras during a pending recovery. No videos or Wi-Fi passwords are saved by the receiver.

## Troubleshooting

- **Camera not found.** Disconnect Mimo. Check Bluetooth, Wi-Fi and the Windows permissions for nearby devices and location. Try power cycling the camera. Windows must identify the camera network by name. Network policies or an overlapping subnet can prevent detection.
- **Preview works but the meeting app is blank.** Close any other virtual camera producer. Install the OBS driver, restart the receiver and reselect the camera after a resolution change.
- **Stalls or heat.** Prefer 5 GHz at short range. High targets can queue frames even on a fast negotiated link. Keep the front heat sink below the lens unobstructed. Once connected, a short press of DISP can turn off the screen. Stop if the camera overheats.
- **No card.** Streaming was tested without a card. The program does not require a card and refuses to start the main stream if it cannot verify the settings. No firmware is included. This is an experimental community project.

Run `python -m unittest discover -v` inside the virtual environment for offline protocol and state-machine tests. Hardware validation requires checking the live resolution, frame rate, stop and recovery on a real camera.

## 中文使用指南

初代 Osmo Action（AC101）可以直接向 Windows 传输原生 H.264。电脑通过蓝牙发起配对，再加入相机自己的 Wi-Fi。USB 可供电，选择「取消」留在拍摄预览即可。

1. 安装 Windows 版 Python 3.12（64 位，含 Tk 和启动器）。需要在会议软件使用时安装 OBS Studio，保留虚拟摄像头驱动。
2. 解压本仓库后双击 **start.cmd**。首次安装需要联网。先打开电脑蓝牙和 Wi-Fi，再打开相机，断开手机 Mimo。
3. 点击 **Connect**。若相机弹出 OSMO 请求，点接受。常用档为 1080p60、18 Mbps。2.7K60 推荐从 20 或 26 Mbps 开始。60 Mbps 是实验档，实测会明显掉帧。
4. 会议软件选择 **OBS Virtual Camera**。麦克风另选。不要同时在 OBS 里启动虚拟摄像头。相机热点会占用无线网卡，需同时上网时可用有线网络。
5. 用完点 **Stop**，等待相机恢复设置再断电。无卡也能接收。相机长时间工作会发热，保持散热槽通风。出现温度警告时先停用。

## Credits and license

MIT. Based in part on [KonradIT/osmosis](https://github.com/KonradIT/osmosis/tree/support-osmo-action-1) and its AC101 research. See [the upstream license](Osmosis-LICENSE.txt). Additional protocol references include [dimadesu/dji-remote](https://github.com/dimadesu/dji-remote), [xaionaro-go/djictl](https://github.com/xaionaro-go/djictl) and [osmo-action1-rtmp](https://github.com/m0h31h31/osmo-action1-rtmp). External dependencies retain their own licenses. DJI and OBS do not sponsor this project.
