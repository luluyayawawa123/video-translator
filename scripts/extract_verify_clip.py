#!/usr/bin/env python3
"""
extract_verify_clip.py - video-translator 统一靶向多模态复核切片工具

用途：
在阶段 4 原语纠错遇到存疑词、轻声尾音、专名或说话人归属争议时，严禁随手用 `-c copy`
切紧贴时间轴的短片（易因时间轴偏早误差或关键帧截断把词尾切掉）。本脚本统一：
1. 强制前后各外扩 2.0 秒（可调 --pad-sec），彻底兜住时间轴误差与完整前后语境。
2. 精准重编码导出纯音频 MP3（零关键帧偏移、无画面干扰），可选 --loudnorm 做轻度响度增强，
   让 -28 dB 级别的轻声尾音清晰可闻。
3. 自动计算并输出目标区间前后 1.0 秒内每 50ms 的真实音频响度（dBFS 能量条），
   提供客观物理声学证据，杜绝因漏听轻音造成的误判。
4. 可选 --frames-fps N，在目标区间额外导出带毫秒时间码的网格图（Contact Sheet）供核查画面名牌/口型。

仅依赖 Python 标准库与系统 ffmpeg/ffprobe。
"""

import argparse
import json
import math
import re
import struct
import subprocess
import sys
import wave
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def parse_time_to_sec(val: str) -> float:
    s = str(val).strip().replace("：", ":").replace("，", ",").replace(".", ",")
    m_hms = re.fullmatch(r"(\d+):(\d{1,2}):(\d{1,2})(?:,(\d{1,3}))?", s)
    if m_hms:
        h, mi, se, ms = m_hms.groups()
        ms_val = int(ms.ljust(3, "0")) if ms else 0
        return int(h) * 3600 + int(mi) * 60 + int(se) + ms_val / 1000.0
    m_ms = re.fullmatch(r"(\d+):(\d{1,2})(?:,(\d{1,3}))?", s)
    if m_ms:
        mi, se, ms = m_ms.groups()
        ms_val = int(ms.ljust(3, "0")) if ms else 0
        return int(mi) * 60 + int(se) + ms_val / 1000.0
    return float(str(val).strip())


def fmt_hms(sec: float) -> str:
    ms_total = max(0, int(round(sec * 1000)))
    h = ms_total // 3600000
    m = (ms_total % 3600000) // 60000
    s = (ms_total % 60000) // 1000
    ms = ms_total % 1000
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def run_cmd(cmd: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def get_duration(video_path: Path) -> float:
    res = run_cmd([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1",
        str(video_path),
    ], timeout=30)
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(f"无法探测视频时长: {res.stderr[-300:]}")
    return float(res.stdout.strip())


def compute_waveform_profile(wav_path: Path, clip_start: float, focus_start: float, focus_end: float) -> list[dict]:
    """对目标区间前后各 1.0s 计算每 50ms 的 RMS dBFS，返回清晰可读的能量剖面。"""
    with wave.open(str(wav_path), "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        samples = struct.unpack(f"<{n}h", w.readframes(n))

    step = 0.05
    win = max(1, int(sr * step))
    rel_from = max(0.0, (focus_start - 1.0) - clip_start)
    rel_to = min(len(samples) / sr, (focus_end + 1.0) - clip_start)

    rows = []
    t = rel_from
    while t + step <= rel_to + 1e-6:
        idx = int(round(t * sr))
        chunk = samples[idx:idx + win]
        if not chunk:
            break
        rms = math.sqrt(sum(x * x for x in chunk) / len(chunk)) / 32768.0
        db = round(20 * math.log10(rms + 1e-9), 1)
        abs_t = clip_start + t
        marker = "IN" if (focus_start - 0.001 <= abs_t <= focus_end + 0.001) else ("PRE" if abs_t < focus_start else "POST")
        bar = "#" * max(0, int((db + 60) / 2))
        rows.append({
            "abs_time": fmt_hms(abs_t),
            "abs_sec": round(abs_t, 2),
            "zone": marker,
            "db": db,
            "bar": bar,
        })
        t += step
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="video-translator 统一靶向多模态复核切片工具")
    parser.add_argument("video", type=Path, help="源视频绝对路径")
    parser.add_argument("start", help="目标字幕起始时间（支持 HH:MM:SS,mmm / MM:SS.mmm / 秒数）")
    parser.add_argument("end", help="目标字幕结束时间")
    parser.add_argument("out_dir", type=Path, help="临时输出目录（如 <temp_dir>\\verify）")
    parser.add_argument("--tag", default="clip", help="输出文件名前缀标识（如 id166）")
    parser.add_argument("--pad-sec", type=float, default=2.0, help="前后强制外扩秒数（默认 2.0s，最小 1.5s）")
    parser.add_argument("--loudnorm", action="store_true", help="对导出 MP3 做响度增强（便于听清 -28dB 极轻尾音）")
    parser.add_argument("--frames-fps", type=float, default=0.0, help="可选：按指定 FPS（如 5）导出目标区画面网格图看名牌/口型")
    args = parser.parse_args()

    try:
        video_path = args.video.expanduser().resolve(strict=True)
        out_dir = args.out_dir.expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)

        duration = get_duration(video_path)
        t_start = parse_time_to_sec(args.start)
        t_end = parse_time_to_sec(args.end)
        if t_end <= t_start:
            raise ValueError(f"结束时间必须大于开始时间: {args.start} -> {args.end}")

        pad = max(1.5, args.pad_sec)
        clip_start = max(0.0, t_start - pad)
        clip_end = min(duration, t_end + pad)
        clip_dur = max(0.5, clip_end - clip_start)

        safe_tag = re.sub(r"[^A-Za-z0-9_-]+", "_", args.tag).strip("_") or "clip"
        mp3_path = out_dir / f"verify_{safe_tag}.mp3"
        wav_path = out_dir / f"_verify_{safe_tag}_raw.wav"

        # 1) 精准提取原始 16kHz 单声道 WAV（用于计算未经增益篡改的真实物理 dBFS 波形）
        # 使用输出侧精确裁剪（先 input seek 到 clip_start-5 再精确 -ss 补齐），兼顾速度与采样点级精度
        coarse_seek = max(0.0, clip_start - 5.0)
        fine_seek = clip_start - coarse_seek
        cmd_wav = [
            "ffmpeg", "-y",
            "-ss", f"{coarse_seek:.6f}",
            "-i", str(video_path),
            "-ss", f"{fine_seek:.6f}",
            "-t", f"{clip_dur:.6f}",
            "-vn", "-ac", "1", "-ar", "16000",
            str(wav_path),
        ]
        res_wav = run_cmd(cmd_wav)
        if res_wav.returncode != 0 or not wav_path.is_file():
            raise RuntimeError(f"提取 WAV 失败: {res_wav.stderr[-300:]}")

        # 2) 导出给 read_file 听音的 MP3（保留原声立体声/清晰度，可选响度增强）
        af_args = ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"] if args.loudnorm else []
        cmd_mp3 = [
            "ffmpeg", "-y",
            "-ss", f"{coarse_seek:.6f}",
            "-i", str(video_path),
            "-ss", f"{fine_seek:.6f}",
            "-t", f"{clip_dur:.6f}",
            "-vn", *af_args,
            "-c:a", "libmp3lame", "-b:a", "192k",
            str(mp3_path),
        ]
        res_mp3 = run_cmd(cmd_mp3)
        if res_mp3.returncode != 0 or not mp3_path.is_file():
            raise RuntimeError(f"导出 MP3 失败: {res_mp3.stderr[-300:]}")

        # 3) 计算 50ms 物理音量剖面并清理临时 WAV
        waveform = compute_waveform_profile(wav_path, clip_start, t_start, t_end)
        wav_path.unlink(missing_ok=True)

        # 生成简明文本波形表便于 AI 直接判读句尾后是否还有语音能量
        post_speech = [r for r in waveform if r["zone"] == "POST" and r["db"] > -40.0]
        pre_speech = [r for r in waveform if r["zone"] == "PRE" and r["db"] > -40.0]
        waveform_lines = [
            f"{r['abs_time']} [{r['zone']:4s}] {r['db']:5.1f} dB | {r['bar']}"
            for r in waveform
        ]
        waveform_txt = out_dir / f"verify_{safe_tag}_waveform.txt"
        waveform_txt.write_text("\n".join(waveform_lines) + "\n", encoding="utf-8")

        # 4) 可选：导出带时间戳的画面拼图供看名牌/口型
        frames_path = None
        if args.frames_fps > 0:
            v_start = max(0.0, t_start - 0.5)
            v_end = min(duration, t_end + 1.0)
            v_dur = min(6.0, max(0.5, v_end - v_start))
            n_frames = max(1, min(16, int(math.ceil(v_dur * args.frames_fps))))
            cols = min(4, n_frames)
            rows = int(math.ceil(n_frames / cols))
            frames_path = out_dir / f"verify_{safe_tag}_frames.png"
            font = r"C\:/Windows/Fonts/arialbd.ttf"
            vf = (
                f"fps={args.frames_fps},"
                "scale=360:-1,"
                f"drawtext=fontfile='{font}':"
                f"text='%{{pts\\:hms\\:{v_start:.3f}}}':"
                "x=8:y=8:fontsize=22:fontcolor=yellow:box=1:boxcolor=black@0.7,"
                f"tile={cols}x{rows}"
            )
            c_seek = max(0.0, v_start - 5.0)
            f_seek = v_start - c_seek
            cmd_img = [
                "ffmpeg", "-y",
                "-ss", f"{c_seek:.6f}",
                "-i", str(video_path),
                "-ss", f"{f_seek:.6f}",
                "-t", f"{v_dur:.6f}",
                "-vf", vf,
                "-frames:v", "1",
                str(frames_path),
            ]
            res_img = run_cmd(cmd_img)
            if res_img.returncode != 0 or not frames_path.is_file():
                frames_path = None

        report = {
            "status": "ready",
            "audio_mp3": str(mp3_path),
            "waveform_txt": str(waveform_txt),
            "frames_png": str(frames_path) if frames_path else None,
            "target_window": f"{fmt_hms(t_start)} -> {fmt_hms(t_end)}",
            "extracted_window": f"{fmt_hms(clip_start)} -> {fmt_hms(clip_end)} (pad={pad:.1f}s, dur={clip_dur:.2f}s)",
            "loudnorm_applied": args.loudnorm,
            "post_1s_active_slots_gt_minus40db": len(post_speech),
            "post_1s_peak_db": max((r["db"] for r in waveform if r["zone"] == "POST"), default=-99.0),
            "pre_1s_active_slots_gt_minus40db": len(pre_speech),
            "waveform_preview": waveform_lines,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
