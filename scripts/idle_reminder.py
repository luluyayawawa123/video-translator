#!/usr/bin/env python3
"""
idle_reminder.py - video-translator 2分钟超时沙雕音频提醒 & 完工播报工具（100% Python 标准库）

工作原理：
1. `start --stage proofread|style --delay 120`:
   0.1秒内派生彻底脱钩的后台看门狗进程并立刻返回 token（绝不阻塞父终端）。
   若在 delay 秒内收到 `cancel <token>`，看门狗静默退出、全程零打扰；
   若超过 delay 秒未提交，自动弹出置顶大按钮提醒窗口并用 Windows 原生 winsound 无限循环播放预制 WAV。
   用户点窗口关闭/大按钮，或 AI 收到提交后执行 `cancel <token>`，均瞬间静音关闭。
2. `cancel <token>` / `cancel --all`:
   立即撤销未到点的倒计时，或关闭正在循环响铃的提醒窗口。
3. `play-done`:
   后台脱钩单次播放 `notify_done.wav`（清脆“叮”+短句播报完工，不循环、不弹窗）。

仅依赖 Python 标准库（winsound / tkinter / subprocess），零第三方依赖，离线瞬响。
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

SCRIPT_DIR = Path(__file__).resolve().parent
ASSETS_DIR = SCRIPT_DIR.parent / "assets"
STATE_DIR = Path(tempfile.gettempdir()) / "video_translator_reminders"

STAGE_CONFIG = {
    "proofread": {
        "wav": "remind_proofread.wav",
        "title": "⚠ 老板别摸鱼！原语纠错等你勾选",
        "heading": "原语纠错已完成，菜单已等你 2 分钟！",
        "body": "AI 已把潜在错词列好，快回 Antigravity 勾选确认吧。\n点击下方按钮（或直接提交菜单）即可闭嘴。",
        "btn": "我回来了，闭嘴干活！",
    },
    "style": {
        "wav": "remind_style.wav",
        "title": "📣 呼叫老板！翻译风格等你翻牌子",
        "heading": "翻译风格菜单已备好，等你 2 分钟啦！",
        "body": "翻译风格预设已全部列齐，就等你选好风格开翻。\n点击下方按钮（或直接提交菜单）即可闭嘴。",
        "btn": "这就去选，快闭嘴！",
    },
}


def _cleanup_stale_states(max_age_sec: float = 7200.0):
    if not STATE_DIR.is_dir():
        return
    now = time.time()
    for p in STATE_DIR.iterdir():
        try:
            if now - p.stat().st_mtime > max_age_sec:
                p.unlink(missing_ok=True)
        except OSError:
            pass


def _spawn_detached(args: list[str]) -> int:
    """派生彻底脱钩、无控制台黑框的独立后台进程，确保父 shell 0.1s 立刻返回。"""
    creationflags = 0
    if sys.platform == "win32":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
    )
    return proc.pid


def cmd_start(stage: str, delay_sec: float, max_ring_sec: float) -> dict:
    if stage not in STAGE_CONFIG:
        raise ValueError(f"不支持的 stage: {stage}（可选: {list(STAGE_CONFIG.keys())}）")
    wav_path = ASSETS_DIR / STAGE_CONFIG[stage]["wav"]
    if not wav_path.is_file():
        raise FileNotFoundError(f"缺少音频文件: {wav_path}")

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    _cleanup_stale_states()

    token = f"{stage}_{uuid.uuid4().hex[:10]}"
    state_file = STATE_DIR / f"{token}.json"
    pid = _spawn_detached([
        "_watch",
        "--token", token,
        "--stage", stage,
        "--delay", str(delay_sec),
        "--max-ring", str(max_ring_sec),
    ])
    state_file.write_text(
        json.dumps({"token": token, "pid": pid, "stage": stage, "created_at": time.time()}, ensure_ascii=False),
        encoding="utf-8",
    )
    return {
        "status": "armed",
        "token": token,
        "pid": pid,
        "stage": stage,
        "delay_sec": delay_sec,
        "wav": str(wav_path),
    }


def cmd_cancel(token: str | None, cancel_all: bool) -> dict:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    targets: list[str] = []
    if cancel_all:
        for f in STATE_DIR.glob("*.json"):
            targets.append(f.stem)
    elif token:
        targets.append(token)
    else:
        raise ValueError("必须指定 <token> 或 --all")

    cancelled = []
    for t in targets:
        (STATE_DIR / f"{t}.cancel").write_text("cancel", encoding="utf-8")
        cancelled.append(t)

    # 给后台进程一点时间响应 cancel 信号并停音退出
    if cancelled:
        time.sleep(0.35)
        for t in cancelled:
            (STATE_DIR / f"{t}.json").unlink(missing_ok=True)
            (STATE_DIR / f"{t}.cancel").unlink(missing_ok=True)

    return {"status": "cancelled", "tokens": cancelled}


def cmd_play_done() -> dict:
    wav_path = ASSETS_DIR / "notify_done.wav"
    if not wav_path.is_file():
        raise FileNotFoundError(f"缺少完工提示音频: {wav_path}")
    # 直接同步播完 1 遍（约 7 秒），避免派生子进程在命令退出时被宿主 Job Object 提前终止
    _worker_play_once(str(wav_path))
    return {"status": "played_once", "wav": str(wav_path)}


def cmd_watch_foreground(stage: str, delay_sec: float, max_ring_sec: float, token: str | None) -> int:
    """直接在前台运行看门狗（由宿主以 IsDaemon=true / WaitMsBeforeAsync=500 托管在后台持续运行）。"""
    if stage not in STAGE_CONFIG:
        raise ValueError(f"不支持的 stage: {stage}（可选: {list(STAGE_CONFIG.keys())}）")
    wav_path = ASSETS_DIR / STAGE_CONFIG[stage]["wav"]
    if not wav_path.is_file():
        raise FileNotFoundError(f"缺少音频文件: {wav_path}")

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    _cleanup_stale_states()

    tok = token or f"{stage}_{uuid.uuid4().hex[:10]}"
    state_file = STATE_DIR / f"{tok}.json"
    state_file.write_text(
        json.dumps({"token": tok, "pid": os.getpid(), "stage": stage, "created_at": time.time()}, ensure_ascii=False),
        encoding="utf-8",
    )
    print(json.dumps({"status": "watching", "token": tok, "pid": os.getpid(), "stage": stage, "delay_sec": delay_sec}, ensure_ascii=False), flush=True)
    _worker_watch(tok, stage, delay_sec, max_ring_sec)
    return 0


def _worker_play_once(wav_path: str):
    if sys.platform == "win32":
        import winsound
        winsound.PlaySound(wav_path, winsound.SND_FILENAME)


def _worker_watch(token: str, stage: str, delay_sec: float, max_ring_sec: float):
    cancel_flag = STATE_DIR / f"{token}.cancel"
    state_file = STATE_DIR / f"{token}.json"

    # 1) 静默倒计时阶段（每 0.25s 检查取消标记）
    deadline = time.time() + max(0.0, delay_sec)
    while time.time() < deadline:
        if cancel_flag.exists():
            state_file.unlink(missing_ok=True)
            cancel_flag.unlink(missing_ok=True)
            return
        time.sleep(0.25)

    if cancel_flag.exists():
        state_file.unlink(missing_ok=True)
        cancel_flag.unlink(missing_ok=True)
        return

    # 2) 超时未操作 -> 弹出置顶窗口 + Windows 原生 winsound 无限循环播放 WAV
    cfg = STAGE_CONFIG[stage]
    wav_path = str(ASSETS_DIR / cfg["wav"])
    ring_start = time.time()

    if sys.platform != "win32":
        state_file.unlink(missing_ok=True)
        return

    import winsound
    import tkinter as tk

    def stop_sound():
        try:
            winsound.PlaySound(None, 0)
        except Exception:
            pass

    winsound.PlaySound(wav_path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)

    try:
        root = tk.Tk()
        root.title(cfg["title"])
        root.configure(bg="#1A1D24")
        root.resizable(False, False)
        root.attributes("-topmost", True)

        w, h = 480, 230
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 3)
        root.geometry(f"{w}x{h}+{x}+{y}")

        closed = {"flag": False}

        def on_close():
            if closed["flag"]:
                return
            closed["flag"] = True
            stop_sound()
            state_file.unlink(missing_ok=True)
            cancel_flag.unlink(missing_ok=True)
            try:
                root.destroy()
            except Exception:
                pass

        root.protocol("WM_DELETE_WINDOW", on_close)

        lbl_head = tk.Label(
            root,
            text=cfg["heading"],
            font=("Microsoft YaHei UI", 14, "bold"),
            fg="#FFD166",
            bg="#1A1D24",
            pady=14,
        )
        lbl_head.pack()

        lbl_body = tk.Label(
            root,
            text=cfg["body"],
            font=("Microsoft YaHei UI", 10),
            fg="#E5E9F0",
            bg="#1A1D24",
            justify="center",
            pady=6,
        )
        lbl_body.pack()

        btn = tk.Button(
            root,
            text=cfg["btn"],
            command=on_close,
            font=("Microsoft YaHei UI", 12, "bold"),
            fg="#FFFFFF",
            bg="#E63946",
            activebackground="#C1121F",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=26,
            pady=10,
            cursor="hand2",
        )
        btn.pack(pady=18)

        def poll():
            if closed["flag"]:
                return
            if cancel_flag.exists():
                on_close()
                return
            if max_ring_sec > 0 and (time.time() - ring_start) >= max_ring_sec:
                # 超过最长响铃上限自动静音，防止无人时无限循环
                stop_sound()
                lbl_head.config(text="已自动静音（等待你回到电脑操作）")
                return
            root.after(250, poll)

        root.after(250, poll)
        root.lift()
        root.focus_force()
        root.mainloop()
    finally:
        stop_sound()
        state_file.unlink(missing_ok=True)
        cancel_flag.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="video-translator 2分钟超时沙雕音频提醒 & 完工播报")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_watch_fg = sub.add_parser("watch", help="在前台运行看门狗（配合宿主 IsDaemon=true 后台托管，不被 Job Object 提前杀掉）")
    p_watch_fg.add_argument("--stage", choices=list(STAGE_CONFIG.keys()), required=True)
    p_watch_fg.add_argument("--delay", type=float, default=120.0, help="触发延迟秒数（默认 120s / 2 分钟）")
    p_watch_fg.add_argument("--max-ring", type=float, default=1800.0, help="最长循环响铃保护秒数（默认 1800s / 30 分钟）")
    p_watch_fg.add_argument("--token", help="可选自定义 token，默认自动生成")

    p_start = sub.add_parser("start", help="启动后台倒计时提醒（仅独立终端使用；Agent 内请用 watch + IsDaemon=true）")
    p_start.add_argument("--stage", choices=list(STAGE_CONFIG.keys()), required=True)
    p_start.add_argument("--delay", type=float, default=120.0, help="触发延迟秒数（默认 120s / 2 分钟）")
    p_start.add_argument("--max-ring", type=float, default=1800.0, help="最长循环响铃保护秒数（默认 1800s / 30 分钟）")

    p_cancel = sub.add_parser("cancel", help="取消倒计时或关闭正在响铃的提醒窗口")
    p_cancel.add_argument("token", nargs="?", help="watch/start 的 token")
    p_cancel.add_argument("--all", action="store_true", help="取消全部活动提醒")

    sub.add_parser("play-done", help="单次同步播报完工提示音（约 7 秒播完即停，不循环、不弹窗）")

    # 内部后台子进程入口
    p_watch = sub.add_parser("_watch")
    p_watch.add_argument("--token", required=True)
    p_watch.add_argument("--stage", required=True)
    p_watch.add_argument("--delay", type=float, default=120.0)
    p_watch.add_argument("--max-ring", type=float, default=1800.0)

    p_once = sub.add_parser("_play_once")
    p_once.add_argument("--wav", required=True)

    args = parser.parse_args()
    try:
        if args.cmd == "watch":
            return cmd_watch_foreground(args.stage, args.delay, args.max_ring, args.token)
        if args.cmd == "start":
            print(json.dumps(cmd_start(args.stage, args.delay, args.max_ring), ensure_ascii=False))
        elif args.cmd == "cancel":
            print(json.dumps(cmd_cancel(args.token, args.all), ensure_ascii=False))
        elif args.cmd == "play-done":
            print(json.dumps(cmd_play_done(), ensure_ascii=False))
        elif args.cmd == "_watch":
            _worker_watch(args.token, args.stage, args.delay, args.max_ring)
        elif args.cmd == "_play_once":
            _worker_play_once(args.wav)
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
