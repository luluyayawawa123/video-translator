#!/usr/bin/env python3
"""
prepare_video_segments.py - video-translator 视频定位、双模式并行预处理与精确关键帧无损分段工具

工作顺序（绝不颠倒）：
1. 根据绝对路径或无后缀视频主名定位源视频（优先 Windows 实际 Downloads 目录，兜底 Desktop 与当前目录，
   自动排除 _hevc_ / _h264_ / _burned 压制副本）。
2. 用 ffprobe 探测完整元数据与视频 packet 索引（时长、原生有理数帧率、CFR/VFR 判定、分辨率、编码、码率、体积）。
3. 【双模式全局整片并行压制预处理】
   - 默认 dynamic 动态采样模式：CFR 取 min(source_fps, 24)（低帧率不补帧），VFR 依据实际 PTS 与有效峰值帧率
     取 min(effective_peak_fps, 24) 并按真实 PTS 重采样，绝不改变播放速度与音画同步；
   - 可选 static 静态采样模式（--sampling-mode static）：保留原有 2 FPS 轻量化方案（min(source_fps, 2)）；
   - 参数优先级：显式 --target-fps > --sampling-mode 预设 > 默认 dynamic 模式；
   - 动态 GOP：gop_size = max(1, round(target_fps * 2))（目标约 2 秒一个关键帧），强制 -bf 0 关闭 B 帧；
   - 全局相位一致并行压制：基于 Fraction 有理数与全局输出帧编号划分并行边界（段长尽量对齐 GOP 整数倍），
     使用 -ss <keyframe> -copyts + 全局 fps 网格 + trim=start_pts=<start_frame> + setpts=PTS-STARTPTS +
     -r <num>/<den> + -video_track_timescale，使每段与单进程连续压制逐帧对齐、零接缝漂移；
   - 分辨率：短边 > 720p 缩至 720p（兼顾横竖屏不拉伸），<= 720p 保持原分辨率不放大；
   - 编码器（按采样模式分档，回退链均保持 hevc_nvenc -> h264_nvenc -> libx264，NVENC 并发冲突自动串行退避重试）：
     - dynamic（默认）：hevc_nvenc (p7/vbr/cq28) -> h264_nvenc (p7/vbr/cq27) -> libx264 (fast/crf24)
     - static（2 FPS）：hevc_nvenc (p5/vbr/cq26) -> h264_nvenc (p5/vbr/cq23) -> libx264 (fast/crf23)
   - 音频：不分段，从原视频整轨挂回（aac/mp3/ac3/eac3/alac 优先 -c:a copy，其余或封装失败兜底 aac 96k），
     保留原始音视频相对起点偏移，+faststart；
   - 增强时间轴硬校验：校验音视频时长、首帧视频 PTS、首个有效音频时间戳、音画相对起点、全局 PTS 连续性、
     并行接缝间隔、输出总帧数、时间轴累积漂移及实际关键帧/GOP 分布；任一硬指标不达标则拒绝继续。
4. 对压制好的完整 compressed_full.mp4 执行精确关键帧无损分段
   （总长 <= 210s 免切分；180s 步长、尾片 <= 45s 并入前段、前后 5s 双向 Overlap、-c copy 无损切分、
   精确计算真实 clip_offset_sec）。
5. 支持 `--make-fps-probe` 基于【原始源视频】生成 5 秒带逐帧编号+毫秒水印的探针视频用于实测当前环境真实 FPS。
6. 支持 `--cleanup <temp_dir>` 彻底清理临时目录并校验零残留。

仅依赖 Python 标准库与系统 ffmpeg/ffprobe。
"""

import argparse
import bisect
import hashlib
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from multiprocessing import Pool, cpu_count
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v")
MP4_COPY_VIDEO_CODECS = {"h264", "hevc", "av1", "mpeg4"}
MP4_COPY_AUDIO_CODECS = {"aac", "mp3", "ac3", "eac3", "alac"}

# 常见标准有理数帧率（用于精准识别 NTSC 与标准帧率，避免浮点舍入累积漂移）
STANDARD_FPS_RATIONALS: tuple[Fraction, ...] = (
    Fraction(1, 1),
    Fraction(2, 1),
    Fraction(5, 1),
    Fraction(10, 1),
    Fraction(12, 1),
    Fraction(15, 1),
    Fraction(20, 1),
    Fraction(24000, 1001),  # 23.976
    Fraction(24, 1),
    Fraction(25, 1),
    Fraction(30000, 1001),  # 29.97
    Fraction(30, 1),
    Fraction(48, 1),
    Fraction(50, 1),
    Fraction(60000, 1001),  # 59.94
    Fraction(60, 1),
    Fraction(120000, 1001),
    Fraction(120, 1),
)

DYNAMIC_MAX_FPS = Fraction(24, 1)
STATIC_MAX_FPS = Fraction(2, 1)


def run_cmd(cmd: list[str], timeout: int = 1800) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def parse_fps_fraction(rate_str: str | float | int | None) -> Fraction | None:
    """将帧率字符串（如 '24000/1001'、'23.976'、'24'）精准解析为 Fraction 有理数。"""
    if rate_str is None:
        return None
    if isinstance(rate_str, Fraction):
        return rate_str if rate_str > 0 else None
    if isinstance(rate_str, int):
        return Fraction(rate_str, 1) if rate_str > 0 else None
    if isinstance(rate_str, float):
        if not math.isfinite(rate_str) or rate_str <= 0:
            return None
        rate_str = f"{rate_str:.6f}".rstrip("0").rstrip(".")

    s = str(rate_str).strip()
    if not s or s in ("0/0", "N/A", "0", "0.0"):
        return None
    if "/" in s:
        num_s, den_s = s.split("/", 1)
        try:
            n = int(num_s.strip())
            d = int(den_s.strip())
            if n > 0 and d > 0:
                return Fraction(n, d)
            return None
        except ValueError:
            try:
                nf, df = float(num_s), float(den_s)
                if nf > 0 and df > 0:
                    return snap_standard_fps(Fraction(nf / df).limit_denominator(10000))
            except ValueError:
                return None
            return None

    try:
        val = float(s)
        if not math.isfinite(val) or val <= 0:
            return None
        # 若为常见 NTSC 小数简写（23.976 / 29.97 / 59.94），精准还原标准分数
        for std in (Fraction(24000, 1001), Fraction(30000, 1001), Fraction(60000, 1001), Fraction(120000, 1001)):
            if abs(val - float(std)) / float(std) <= 0.0005:
                return std
        return Fraction(s).limit_denominator(10000)
    except (ValueError, ZeroDivisionError):
        return None


def snap_standard_fps(fps: Fraction, rel_tol: float = 0.0004) -> Fraction:
    """
    若给定有理数帧率已精确属于标准帧率则原样返回；
    否则在相对误差 <= rel_tol 的标准帧率中选取最接近项（避免 24/1 与 24000/1001 混淆，两者差约 0.001）。
    """
    if fps in STANDARD_FPS_RATIONALS:
        return fps
    fval = float(fps)
    best: Fraction | None = None
    best_err = rel_tol
    for std in STANDARD_FPS_RATIONALS:
        sval = float(std)
        err = abs(fval - sval) / sval
        if err <= best_err:
            best_err = err
            best = std
    return best if best is not None else fps


def format_fps_rational(fps: Fraction) -> str:
    return f"{fps.numerator}/{fps.denominator}"


def parse_fps(rate_str: str) -> float | None:
    frac = parse_fps_fraction(rate_str)
    return round(float(frac), 3) if frac else None


def compute_gop_size(target_fps: Fraction) -> int:
    """目标最大 GOP 时长约为 2 秒：gop_size = max(1, round(target_fps * 2))。"""
    return max(1, int(round(float(target_fps) * 2.0)))


def choose_video_track_timescale(target_fps: Fraction) -> int | None:
    """
    为 MP4 视频轨选择使每帧时长严格为整数 tick 的 timescale：
    帧时长 = den / num 秒 -> 若 timescale = num * k，则每帧 ticks = k * den（严格整数）。
    """
    num = target_fps.numerator
    if num <= 0 or num > 90000:
        return None
    if num >= 10000:
        return num
    k = max(1, math.ceil(10000 / num))
    ts = num * k
    return ts if ts <= 90000 else num


def is_burned_output(stem: str) -> bool:
    low = stem.lower()
    return "_hevc_" in low or "_h264_" in low or "_burned" in low


def get_windows_downloads_dir() -> Path:
    """获取 Windows 实际 Downloads 目录（支持注册表重定向目录），非 Windows 回退 ~/Downloads。"""
    default_dl = Path.home() / "Downloads"
    if os.name != "nt":
        return default_dl
    try:
        import winreg  # type: ignore

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            raw_val, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
            if raw_val:
                expanded = Path(os.path.expandvars(str(raw_val)))
                if expanded.is_dir():
                    return expanded
    except Exception:
        pass
    return default_dl


def locate_video(query: str) -> tuple[Path | None, list[str]]:
    """根据完整路径或无后缀主名查找源视频（实际 Downloads 优先，Desktop 与当前目录兜底）。"""
    cleaned = query.strip().strip('"').strip("'")
    p = Path(cleaned).expanduser()
    if p.is_file():
        return p.resolve(), [str(p.resolve())]

    home = Path.home()
    real_dl = get_windows_downloads_dir()
    search_dirs: list[Path] = []
    for d in (real_dl, home / "Downloads", home / "Desktop", Path.cwd()):
        if d.is_dir():
            rd = d.resolve()
            if rd not in search_dirs:
                search_dirs.append(rd)

    q_stem = Path(cleaned).stem if Path(cleaned).suffix.lower() in VIDEO_EXTS else cleaned
    q_low = q_stem.lower()

    exact_hits: list[Path] = []
    prefix_hits: list[Path] = []
    substr_hits: list[Path] = []

    seen: set[Path] = set()
    for d in search_dirs:
        for item in d.iterdir():
            if not item.is_file() or item.suffix.lower() not in VIDEO_EXTS:
                continue
            resolved = item.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            if is_burned_output(item.stem):
                continue
            stem_low = item.stem.lower()
            if stem_low == q_low:
                exact_hits.append(resolved)
            elif stem_low.startswith(q_low):
                prefix_hits.append(resolved)
            elif q_low in stem_low:
                substr_hits.append(resolved)
        if exact_hits:
            break

    hits = exact_hits or prefix_hits or substr_hits
    if not hits:
        return None, []
    hits.sort(key=lambda x: (len(x.stem), 0 if x.suffix.lower() == ".mp4" else 1))
    if len(exact_hits) == 1:
        return exact_hits[0], [str(exact_hits[0])]
    if len(hits) == 1:
        return hits[0], [str(hits[0])]
    return hits[0], [str(h) for h in hits]


def inspect_video_packets(video_path: Path) -> dict:
    """
    零解码扫描视频容器 packet 索引，一次性获取：
    - 全部关键帧时间戳（升序）
    - 全部视频 packet PTS 列表、首尾 PTS、包总数
    - 基于真实 PTS 间隔分布的 VFR 检测与有效帧率统计
    必要时兜底 frame 扫描以获取关键帧。
    """
    cmd_pkt = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-show_packets",
        "-show_entries", "packet=pts_time,dts_time,duration_time,flags",
        "-of", "csv=p=0",
        str(video_path),
    ]
    res = run_cmd(cmd_pkt, timeout=300)
    pts_list: list[float] = []
    dur_list: list[float] = []
    keyframes: list[float] = []

    if res.returncode == 0 and res.stdout.strip():
        for line in res.stdout.splitlines():
            parts = [p.strip() for p in line.strip().split(",")]
            if len(parts) < 4:
                continue
            pts_s, dts_s, dur_s, flags_s = parts[0], parts[1], parts[2], parts[3]
            t_val: float | None = None
            for cand in (pts_s, dts_s):
                if cand and cand != "N/A":
                    try:
                        t_val = float(cand)
                        break
                    except ValueError:
                        pass
            if t_val is None:
                continue
            d_val = 0.0
            if dur_s and dur_s != "N/A":
                try:
                    d_val = max(0.0, float(dur_s))
                except ValueError:
                    d_val = 0.0
            pts_list.append(t_val)
            dur_list.append(d_val)
            if "K" in flags_s:
                keyframes.append(t_val)

    if not keyframes:
        cmd_frm = [
            "ffprobe",
            "-v", "error",
            "-select_streams", "v:0",
            "-skip_frame", "nokey",
            "-show_entries", "frame=best_effort_timestamp_time,pts_time",
            "-of", "csv=p=0",
            str(video_path),
        ]
        res2 = run_cmd(cmd_frm, timeout=300)
        if res2.returncode == 0 and res2.stdout.strip():
            for line in res2.stdout.splitlines():
                parts = [p.strip() for p in line.strip().split(",") if p.strip() and p.strip() != "N/A"]
                if parts:
                    try:
                        keyframes.append(float(parts[0]))
                    except ValueError:
                        pass

    keyframes = sorted(set(keyframes))
    paired = sorted(zip(pts_list, dur_list), key=lambda x: x[0]) if pts_list else []
    sorted_pts = [p for p, _ in paired]
    sorted_durs = [d for _, d in paired]

    is_vfr = False
    median_dt: float | None = None
    min_dt: float | None = None
    max_dt: float | None = None
    p05_dt: float | None = None
    outlier_ratio = 0.0
    effective_peak_fps: Fraction | None = None
    pts_median_fps: float | None = None

    if len(sorted_pts) >= 3:
        dts = [sorted_pts[i + 1] - sorted_pts[i] for i in range(len(sorted_pts) - 1)]
        pos_dts = [d for d in dts if d > 1e-6]
        if pos_dts:
            pos_dts_sorted = sorted(pos_dts)
            median_dt = statistics.median(pos_dts_sorted)
            min_dt = pos_dts_sorted[0]
            max_dt = pos_dts_sorted[-1]
            p05_idx = min(len(pos_dts_sorted) - 1, max(0, int(len(pos_dts_sorted) * 0.05)))
            p05_dt = pos_dts_sorted[p05_idx]
            pts_median_fps = round(1.0 / median_dt, 3) if median_dt > 0 else None

            # 2.5ms 容差吸收 MKV/WebM 1ms 时间基准量化抖动，防止 CFR 误判为 VFR
            tol = max(0.0025, median_dt * 0.05)
            outliers = sum(1 for d in pos_dts_sorted if abs(d - median_dt) > tol)
            outlier_ratio = outliers / len(pos_dts_sorted)

            has_long_hold = (max_dt > median_dt * 1.5 and (max_dt - median_dt) > 0.015)
            has_fast_burst = (min_dt < median_dt * 0.65 and (median_dt - min_dt) > 0.010)
            if outlier_ratio > 0.02 or has_long_hold or has_fast_burst:
                is_vfr = True

            if p05_dt > 0:
                raw_peak = 1.0 / p05_dt
                # 实测 1/p05_dt 在 MP4 中精度极高，在 MKV 1ms 时基中可能有少量抖动，先用紧容差再放宽并取最近项
                peak_frac = snap_standard_fps(Fraction(raw_peak).limit_denominator(10000), rel_tol=0.0004)
                if peak_frac not in STANDARD_FPS_RATIONALS:
                    peak_frac = snap_standard_fps(Fraction(raw_peak).limit_denominator(1000), rel_tol=0.015)
                if peak_frac.denominator > 1001:
                    peak_frac = Fraction(max(1, int(round(raw_peak))), 1)
                effective_peak_fps = peak_frac

    first_pts = sorted_pts[0] if sorted_pts else None
    last_pts = sorted_pts[-1] if sorted_pts else None
    last_dur = sorted_durs[-1] if sorted_durs else (median_dt or 0.0)
    if last_dur <= 0 and median_dt:
        last_dur = median_dt
    pkt_duration = (last_pts + last_dur - first_pts) if (first_pts is not None and last_pts is not None) else None

    return {
        "keyframes": keyframes,
        "packet_count": len(sorted_pts),
        "sorted_pts": sorted_pts,
        "first_pts": first_pts,
        "last_pts": last_pts,
        "last_duration": last_dur,
        "video_duration_from_packets": pkt_duration,
        "is_vfr": is_vfr,
        "median_dt": median_dt,
        "min_dt": min_dt,
        "max_dt": max_dt,
        "p05_dt": p05_dt,
        "outlier_ratio": round(outlier_ratio, 4),
        "pts_median_fps": pts_median_fps,
        "effective_peak_fps": effective_peak_fps,
    }


def get_keyframes(video_path: Path) -> list[float]:
    return inspect_video_packets(video_path)["keyframes"]


def keyframe_before(kfs: list[float], target: float) -> float:
    if not kfs:
        return 0.0
    if target <= kfs[0]:
        return kfs[0]
    idx = bisect.bisect_right(kfs, target) - 1
    return kfs[idx] if idx >= 0 else kfs[0]


def probe_first_stream_frames(video_path: Path) -> dict:
    """轻量读取首个视频帧和首个音频帧的 PTS（毫秒级耗时，用于精确同步校验）。"""
    out = {"v_first_frame_pts": None, "a_first_frame_pts": None}
    for stream_sel, key in (("v:0", "v_first_frame_pts"), ("a:0", "a_first_frame_pts")):
        res = run_cmd([
            "ffprobe", "-v", "error",
            "-select_streams", stream_sel,
            "-show_frames",
            "-show_entries", "frame=best_effort_timestamp_time,pts_time",
            "-read_intervals", "%+#1",
            "-of", "csv=p=0",
            str(video_path),
        ], timeout=30)
        if res.returncode == 0 and res.stdout.strip():
            first_line = res.stdout.strip().splitlines()[0]
            for part in first_line.split(","):
                part = part.strip()
                if part and part != "N/A":
                    try:
                        out[key] = float(part)
                        break
                    except ValueError:
                        pass
    return out


def probe_video(video_path: Path, inspect_packets: bool = False) -> dict:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_format",
        "-show_streams",
        "-of", "json",
        str(video_path),
    ]
    res = run_cmd(cmd, timeout=60)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe 失败: {res.stderr[-400:]}")
    data = json.loads(res.stdout)
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v_stream:
        raise RuntimeError("未检测到视频流")
    if not a_stream:
        raise RuntimeError("未检测到音频流（无法进行语音口播转录）")

    fmt_duration = float(fmt.get("duration") or v_stream.get("duration") or 0.0)
    v_duration = float(v_stream.get("duration") or fmt_duration)
    a_duration = float(a_stream.get("duration") or fmt_duration)
    size_bytes = int(fmt.get("size") or video_path.stat().st_size)
    bit_rate = int(fmt.get("bit_rate") or 0)
    if bit_rate <= 0 and fmt_duration > 0:
        bit_rate = int(size_bytes * 8 / fmt_duration)
    v_bit_rate = int(v_stream.get("bit_rate") or 0)
    a_bit_rate = int(a_stream.get("bit_rate") or 0)

    width = int(v_stream.get("width") or 0)
    height = int(v_stream.get("height") or 0)

    avg_fps_frac = parse_fps_fraction(v_stream.get("avg_frame_rate", ""))
    r_fps_frac = parse_fps_fraction(v_stream.get("r_frame_rate", ""))

    # 优先用合理范围内的标准有理数帧率（例如 r_frame_rate=24000/1001 与 avg_frame_rate 一致时保留精准分数）
    fps_frac: Fraction | None = None
    if avg_fps_frac and r_fps_frac and float(r_fps_frac) <= 240.0:
        if abs(float(avg_fps_frac) - float(r_fps_frac)) / max(float(r_fps_frac), 1e-6) <= 0.005:
            fps_frac = snap_standard_fps(r_fps_frac)
        else:
            fps_frac = snap_standard_fps(avg_fps_frac)
    elif avg_fps_frac:
        fps_frac = snap_standard_fps(avg_fps_frac)
    elif r_fps_frac and float(r_fps_frac) <= 240.0:
        fps_frac = snap_standard_fps(r_fps_frac)

    fps_float = round(float(fps_frac), 3) if fps_frac else None

    v_start = float(v_stream.get("start_time") or 0.0)
    a_start = float(a_stream.get("start_time") or 0.0)
    fmt_start = float(fmt.get("start_time") or min(v_start, a_start))
    a_sample_rate = int(a_stream.get("sample_rate") or 0)
    a_initial_padding = int(a_stream.get("initial_padding") or 0)
    a_valid_start = a_start + (a_initial_padding / a_sample_rate if a_sample_rate > 0 else 0.0)

    info = {
        "path": str(video_path),
        "filename": video_path.name,
        "stem": video_path.stem,
        "ext": video_path.suffix.lower(),
        "duration_sec": round(fmt_duration, 3),
        "v_duration_sec": round(v_duration, 6),
        "a_duration_sec": round(a_duration, 6),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),  # 历史兼容字段（MiB）
        "size_mb_decimal": round(size_bytes / 1_000_000, 2),
        "size_mib": round(size_bytes / (1024 * 1024), 2),
        "bit_rate_bps": bit_rate,
        "bit_rate_kbps": round(bit_rate / 1000.0, 1),
        "video_bit_rate_bps": v_bit_rate,
        "video_bit_rate_kbps": round(v_bit_rate / 1000.0, 1) if v_bit_rate else 0.0,
        "audio_bit_rate_bps": a_bit_rate,
        "audio_bit_rate_kbps": round(a_bit_rate / 1000.0, 1) if a_bit_rate else 0.0,
        "width": width,
        "height": height,
        "short_side": min(width, height) if (width and height) else height,
        "video_codec": (v_stream.get("codec_name") or "").lower(),
        "audio_codec": (a_stream.get("codec_name") or "").lower(),
        "audio_sample_rate": a_sample_rate,
        "audio_initial_padding": a_initial_padding,
        "native_fps": fps_float,
        "native_fps_rational": format_fps_rational(fps_frac) if fps_frac else None,
        "avg_frame_rate_raw": v_stream.get("avg_frame_rate"),
        "r_frame_rate_raw": v_stream.get("r_frame_rate"),
        "video_time_base": v_stream.get("time_base"),
        "audio_time_base": a_stream.get("time_base"),
        "v_nb_frames": int(v_stream["nb_frames"]) if str(v_stream.get("nb_frames", "")).isdigit() else None,
        "fmt_start_time": fmt_start,
        "v_start_time": v_start,
        "a_start_time": a_start,
        "a_valid_start_time": round(a_valid_start, 6),
        "is_vfr": False,
        "effective_peak_fps_rational": None,
    }

    if inspect_packets:
        pkt_info = inspect_video_packets(video_path)
        info["is_vfr"] = pkt_info["is_vfr"]
        if pkt_info["effective_peak_fps"]:
            info["effective_peak_fps_rational"] = format_fps_rational(pkt_info["effective_peak_fps"])
        if pkt_info["video_duration_from_packets"] and (v_stream.get("duration") in (None, "N/A")):
            info["v_duration_sec"] = round(pkt_info["video_duration_from_packets"], 6)
        if pkt_info["first_pts"] is not None and v_stream.get("start_time") in (None, "N/A"):
            info["v_start_time"] = pkt_info["first_pts"]
        # 当容器 avg_frame_rate 缺失时用实测中位 PTS 帧率兜底
        if not info["native_fps_rational"] and pkt_info["pts_median_fps"]:
            med_f = snap_standard_fps(Fraction(pkt_info["pts_median_fps"]).limit_denominator(1000))
            info["native_fps_rational"] = format_fps_rational(med_f)
            info["native_fps"] = round(float(med_f), 3)
        info["_pkt_info"] = pkt_info

    return info


def resolve_target_fps(
    info: dict,
    sampling_mode: str = "dynamic",
    explicit_target_fps: str | float | None = None,
) -> dict:
    """
    依据优先级决定最终目标帧率（Fraction 有理数）：
    1. 用户显式指定的 --target-fps（最高优先级）
    2. --sampling-mode static -> min(source_fps, 2)
    3. --sampling-mode dynamic（默认）-> CFR 取 min(source_fps, 24)；VFR 依据实际有效峰值帧率取 min(peak_fps, 24)
    """
    is_vfr = bool(info.get("is_vfr", False))
    src_frac = parse_fps_fraction(info.get("native_fps_rational") or info.get("native_fps")) or Fraction(24, 1)
    peak_frac = parse_fps_fraction(info.get("effective_peak_fps_rational")) or src_frac

    if explicit_target_fps is not None:
        tf = parse_fps_fraction(explicit_target_fps)
        if tf is None or tf <= 0:
            raise ValueError(f"非法的 --target-fps 参数值: {explicit_target_fps!r}")
        mode_used = sampling_mode
        source_reason = f"显式指定 --target-fps={explicit_target_fps}（优先于 --sampling-mode {sampling_mode}）"
        override = True
    elif sampling_mode == "static":
        ref_fps = peak_frac if is_vfr else src_frac
        tf = min(ref_fps, STATIC_MAX_FPS)
        mode_used = "static"
        source_reason = f"静态采样模式 static：min(源有效帧率 {float(ref_fps):.3f}, 2) = {float(tf):.3f} FPS"
        override = False
    else:
        ref_fps = peak_frac if is_vfr else src_frac
        tf = min(ref_fps, DYNAMIC_MAX_FPS)
        mode_used = "dynamic"
        if is_vfr:
            source_reason = (
                f"动态采样模式 dynamic（检测到 VFR 可变帧率，按实际 PTS 有效峰值 {float(ref_fps):.3f} FPS "
                f"与 24 FPS 取较小值 -> {float(tf):.3f} FPS）"
            )
        else:
            source_reason = f"动态采样模式 dynamic：min(源帧率 {float(src_frac):.3f}, 24) = {float(tf):.3f} FPS"
        override = False

    gop = compute_gop_size(tf)
    return {
        "sampling_mode": mode_used,
        "explicit_target_fps_override": override,
        "source_is_vfr": is_vfr,
        "source_fps_fraction": src_frac,
        "source_fps": round(float(src_frac), 3),
        "source_fps_rational": format_fps_rational(src_frac),
        "target_fps_fraction": tf,
        "target_fps": round(float(tf), 3),
        "target_fps_rational": format_fps_rational(tf),
        "gop_size": gop,
        "resolution_reason": source_reason,
    }


def _get_available_encoders() -> set[str]:
    res = run_cmd(["ffmpeg", "-hide_banner", "-encoders"], timeout=30)
    enc_text = res.stdout if res.returncode == 0 else ""
    avail: set[str] = set()
    for name in ("hevc_nvenc", "h264_nvenc", "libx264"):
        if name in enc_text:
            avail.add(name)
    return avail


ENCODER_PROFILES: dict[str, dict[str, dict[str, str]]] = {
    "dynamic": {
        "hevc_nvenc": {"preset": "p7", "qflag": "-cq", "qval": "28"},
        "h264_nvenc": {"preset": "p7", "qflag": "-cq", "qval": "27"},
        "libx264": {"preset": "fast", "qflag": "-crf", "qval": "24"},
    },
    "static": {
        "hevc_nvenc": {"preset": "p5", "qflag": "-cq", "qval": "26"},
        "h264_nvenc": {"preset": "p5", "qflag": "-cq", "qval": "23"},
        "libx264": {"preset": "fast", "qflag": "-crf", "qval": "23"},
    },
}


def _resolve_encoder_profile(enc_name: str, sampling_mode: str = "dynamic") -> dict[str, str]:
    mode_key = "static" if sampling_mode == "static" else "dynamic"
    profile_map = ENCODER_PROFILES[mode_key]
    if enc_name not in profile_map:
        raise ValueError(f"不支持的编码器: {enc_name}")
    return profile_map[enc_name]


def build_encoder_flags(enc_name: str, gop_size: int, sampling_mode: str = "dynamic") -> list[str]:
    gop = str(max(1, int(gop_size)))
    prof = _resolve_encoder_profile(enc_name, sampling_mode)
    if enc_name == "hevc_nvenc":
        return ["-c:v", "hevc_nvenc", "-preset", prof["preset"], "-rc", "vbr", "-cq", prof["qval"], "-b:v", "0", "-bf", "0", "-g", gop, "-tag:v", "hvc1"]
    if enc_name == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", prof["preset"], "-rc", "vbr", "-cq", prof["qval"], "-b:v", "0", "-bf", "0", "-g", gop]
    if enc_name == "libx264":
        return ["-c:v", "libx264", "-preset", prof["preset"], "-crf", prof["qval"], "-bf", "0", "-g", gop]
    raise ValueError(f"不支持的编码器: {enc_name}")


def describe_encoder_quality(enc_name: str, sampling_mode: str = "dynamic") -> str:
    prof = _resolve_encoder_profile(enc_name, sampling_mode)
    label = "cq" if prof["qflag"] == "-cq" else "crf"
    return f"{label} {prof['qval']} (preset {prof['preset']})"


def detect_encoder_candidates(
    target_fps: Fraction,
    forced_encoder: str = "auto",
    sampling_mode: str = "dynamic",
) -> list[tuple[str, list[str]]]:
    """
    返回按优先级排列的编码器候选链：
    - auto: hevc_nvenc -> h264_nvenc -> libx264
    - 强制指定单一编码器时仅返回该编码器（供回归测试与诊断验证）。
    """
    gop_size = compute_gop_size(target_fps)
    avail = _get_available_encoders()

    if forced_encoder and forced_encoder != "auto":
        if forced_encoder not in avail:
            raise RuntimeError(f"请求的编码器 {forced_encoder} 在当前 FFmpeg 中不可用（可用: {sorted(avail)}）")
        return [(forced_encoder, build_encoder_flags(forced_encoder, gop_size, sampling_mode=sampling_mode))]

    chain: list[tuple[str, list[str]]] = []
    for name in ("hevc_nvenc", "h264_nvenc", "libx264"):
        if name in avail:
            chain.append((name, build_encoder_flags(name, gop_size, sampling_mode=sampling_mode)))
    if not chain:
        chain.append(("libx264", build_encoder_flags("libx264", gop_size, sampling_mode=sampling_mode)))
    return chain


def detect_preferred_encoder(
    target_fps: float | Fraction = 24,
    sampling_mode: str = "dynamic",
) -> tuple[str, list[str]]:
    tf = parse_fps_fraction(target_fps) or DYNAMIC_MAX_FPS
    return detect_encoder_candidates(tf, forced_encoder="auto", sampling_mode=sampling_mode)[0]


def _build_scale_filter(width: int, height: int) -> tuple[str | None, str]:
    """短边 > 720p 缩至 720p（兼顾横竖屏不拉伸）；<= 720p 保持原尺寸不放大。"""
    short_side = min(width, height) if (width and height) else height
    if short_side > 720:
        if height > width:
            return "scale=720:-2", "720p"
        return "scale=-2:720", "720p"
    return None, f"{short_side}p (keep)"


def _parse_tag_duration(val: str | None) -> float | None:
    if not val:
        return None
    s = str(val).strip()
    if ":" in s:
        parts = s.split(":")
        if len(parts) == 3:
            try:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
            except ValueError:
                return None
    try:
        return float(s)
    except ValueError:
        return None


def _probe_stream_packet_span(path: Path, stream_sel: str) -> float | None:
    """当 MKV/WebM 容器缺失单流 duration 元数据时，零解码读取该流 packet PTS 跨度作为真实流时长。"""
    res = run_cmd([
        "ffprobe", "-v", "error",
        "-select_streams", stream_sel,
        "-show_packets",
        "-show_entries", "packet=pts_time,dts_time,duration_time",
        "-of", "csv=p=0",
        str(path),
    ], timeout=120)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    first_t: float | None = None
    last_t: float | None = None
    last_d = 0.0
    for ln in res.stdout.splitlines():
        parts = [p.strip() for p in ln.strip().split(",")]
        if len(parts) < 3:
            continue
        t_val: float | None = None
        for cand in (parts[0], parts[1]):
            if cand and cand != "N/A":
                try:
                    t_val = float(cand)
                    break
                except ValueError:
                    pass
        if t_val is None:
            continue
        d_val = 0.0
        if parts[2] and parts[2] != "N/A":
            try:
                d_val = max(0.0, float(parts[2]))
            except ValueError:
                d_val = 0.0
        if first_t is None or t_val < first_t:
            first_t = t_val
        if last_t is None or t_val >= last_t:
            last_t = t_val
            last_d = d_val
    if first_t is not None and last_t is not None:
        return max(0.0, (last_t + last_d) - first_t)
    return None


def probe_stream_durations(path: Path) -> dict:
    """读取视频/音频流的起点、时长、首有效音频起点等元数据（MKV/WebM 缺失流时长时读真实流包跨度，避免被异轨偏移拉长）。"""
    res = run_cmd([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration,start_time:stream=codec_type,start_time,duration,sample_rate,initial_padding,nb_frames,bit_rate:stream_tags=DURATION",
        "-of", "json", str(path),
    ], timeout=60)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe 读取流时长失败 {path.name}: {res.stderr[-300:]}")
    data = json.loads(res.stdout)
    fmt = data.get("format", {})
    fmt_dur = float(fmt.get("duration") or 0.0)
    fmt_start = float(fmt.get("start_time") or 0.0)
    out: dict = {"format": {"start": fmt_start, "duration": fmt_dur}}
    for s in data.get("streams", []):
        kind = s.get("codec_type")
        if kind in ("video", "audio") and kind not in out:
            dur = s.get("duration")
            if dur not in (None, "N/A"):
                stream_dur = float(dur)
            else:
                # 优先检查 packet 真实跨度（Matroska 的 tags.DURATION 可能未扣除起始偏移）
                sel = "v:0" if kind == "video" else "a:0"
                pkt_span = _probe_stream_packet_span(path, sel)
                if pkt_span is not None and pkt_span > 0:
                    stream_dur = pkt_span
                else:
                    tag_dur = _parse_tag_duration((s.get("tags") or {}).get("DURATION"))
                    stream_dur = tag_dur if tag_dur is not None else fmt_dur
            start = float(s.get("start_time") or 0.0)
            sr = int(s.get("sample_rate") or 0)
            pad = int(s.get("initial_padding") or 0)
            valid_start = start + (pad / sr if (kind == "audio" and sr > 0) else 0.0)
            out[kind] = {
                "start": start,
                "valid_start": valid_start,
                "duration": stream_dur,
                "nb_frames": int(s["nb_frames"]) if str(s.get("nb_frames", "")).isdigit() else None,
                "bit_rate": int(s.get("bit_rate") or 0),
            }
    return out


def _encode_parallel_worker(args: dict) -> dict:
    """
    多进程并行压制单个【纯视频】段（音频不分段，拼接时整轨挂回）：
    - 所有并行段共享同一全局时间原点（v_start_time）与同一全局有理数输出帧网格（fps=num/den）；
    - 段 0 使用 `fps=num/den:start_time=0`；
    - 非首段先 input seek 到 <= (v_start + start_frame/fps - 0.5s) 的最近关键帧并启用 `-copyts` 保留真实流 PTS，
      再经过 `fps=num/den` 对齐到全局整数帧网格，最后 `trim=start_pts=<start_frame>,setpts=PTS-STARTPTS` 精确截断；
      scale 置于 trim 之后，零额外浪费；
    - 强制指定 `-r num/den` 与 `-video_track_timescale`，确保每段容器时长与帧间隔严格为有理数精确值，
      concat 拼接零碰撞、零相位偏移、零累积误差。
    """
    seg_idx = args["seg_idx"]
    out_path = args["out_path"]
    fps_rat = args["fps_rational"]
    start_frame = int(args["start_frame"])
    v_start = float(args["v_start_time"])
    scale_filter = args.get("scale_filter")

    filters: list[str] = []
    if abs(v_start) > 1e-6:
        filters.append(f"setpts=PTS-({v_start:.9f})/TB")
    if start_frame == 0:
        filters.append(f"fps=fps={fps_rat}:start_time=0")
        filters.append("setpts=PTS-STARTPTS")
    else:
        filters.append(f"fps=fps={fps_rat}")
        filters.append(f"trim=start_pts={start_frame}")
        filters.append("setpts=PTS-STARTPTS")
    if scale_filter:
        filters.append(scale_filter)
    vf = ",".join(filters)

    cmd = ["ffmpeg", "-y"]
    if start_frame > 0 and args["seek_before"] > 0.0:
        cmd += ["-ss", f"{args['seek_before']:.6f}"]
    cmd += [
        "-copyts",
        "-i", args["video_path"],
        "-map", "0:v:0",
        "-an", "-sn", "-dn",
        "-vf", vf,
        "-r", fps_rat,
    ]
    if args.get("timescale"):
        cmd += ["-video_track_timescale", str(args["timescale"])]
    if args.get("frames"):
        cmd += ["-frames:v", str(args["frames"])]
    cmd += [*args["enc_flags"], "-f", "mp4", out_path]

    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600
        )
        if res.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            tail = "\n".join([ln for ln in (res.stderr or "").strip().splitlines() if ln.strip()][-12:])
            return {"ok": False, "seg_idx": seg_idx, "out_path": out_path, "error": tail or f"exit={res.returncode}"}
        return {"ok": True, "seg_idx": seg_idx, "out_path": out_path}
    except Exception as exc:
        return {"ok": False, "seg_idx": seg_idx, "out_path": out_path, "error": str(exc)}


def verify_compressed_timeline(
    src_path: Path,
    out_full: Path,
    src_info: dict,
    target_fps: Fraction,
    gop_size: int,
    n_segs: int,
    frames_per_seg: int,
    v_delay_applied: float,
) -> dict:
    """
    强化版音视频时间轴硬校验（日常轻量级，全部基于 ffprobe 容器/首帧读取）：
    1. 音频时长差 <= 0.1s；视频时长差 <= 1/actual_fps + 0.1s
    2. 首帧视频 PTS 校验 & 首个有效音频时间戳校验 & 音视频相对起点校验
    3. 全局视频 PTS 单调连续性校验
    4. 并行压制接缝间隔校验
    5. 输出总帧数合理性校验
    6. 时间轴累积漂移校验
    7. 实际关键帧 / GOP 分布实测验证（确认 -g 参数确实生效）
    """
    src_d = probe_stream_durations(src_path)
    out_d = probe_stream_durations(out_full)
    out_first = probe_first_stream_frames(out_full)
    out_pkts = inspect_video_packets(out_full)

    frame_iv = float(Fraction(1, 1) / target_fps)
    src_a_dur = src_d["audio"]["duration"]
    out_a_dur = out_d["audio"]["duration"]
    src_v_dur = src_info.get("v_duration_sec") or src_d["video"]["duration"]
    out_v_dur = out_d["video"]["duration"]

    a_diff = out_a_dur - src_a_dur
    v_diff = out_v_dur - src_v_dur
    audio_dur_ok = abs(a_diff) <= 0.1
    video_dur_ok = abs(v_diff) <= frame_iv + 0.1

    # 首帧 PTS 与相对起点校验
    out_v_first = out_first["v_first_frame_pts"] if out_first["v_first_frame_pts"] is not None else out_d["video"]["start"]
    out_a_first = out_first["a_first_frame_pts"] if out_first["a_first_frame_pts"] is not None else out_d["audio"]["start"]
    out_a_valid = out_d["audio"]["valid_start"]
    src_v_start = src_d["video"]["start"]
    src_a_valid = src_d["audio"]["valid_start"]
    src_fmt_start = src_d["format"]["start"]

    expected_v_first = v_delay_applied
    expected_a_start = max(0.0, src_d["audio"]["start"] - src_fmt_start)
    # 原始音画相对偏移 (audio_valid - video_start) 与输出相对偏移对比
    src_rel_av = src_a_valid - src_v_start
    out_rel_av = out_a_valid - out_v_first
    rel_av_diff = out_rel_av - src_rel_av
    # 若原视频在 MKV 中带有 1 帧 AAC priming（23ms），直拷贝到 MP4 后首包偏移 1 帧音频包，已在 v_delay_applied 中对齐
    v_first_ok = abs(out_v_first - expected_v_first) <= 0.05
    a_first_ok = abs(out_a_first - expected_a_start) <= 0.06
    rel_av_ok = abs(rel_av_diff) <= 0.05

    # 全局 PTS 连续性、接缝误差与累积漂移校验
    pts_list = out_pkts["sorted_pts"]
    actual_frame_count = len(pts_list)
    non_monotonic_count = 0
    max_pts_step_err = 0.0
    max_seam_err = 0.0
    seam_details: list[dict] = []

    seam_indices = {i * frames_per_seg for i in range(1, n_segs)} if n_segs > 1 else set()
    for idx in range(1, actual_frame_count):
        dt = pts_list[idx] - pts_list[idx - 1]
        if dt <= 0:
            non_monotonic_count += 1
        step_err = abs(dt - frame_iv)
        if step_err > max_pts_step_err:
            max_pts_step_err = step_err
        if idx in seam_indices:
            if step_err > max_seam_err:
                max_seam_err = step_err
            seam_details.append({
                "frame_index": idx,
                "prev_pts_sec": round(pts_list[idx - 1], 6),
                "curr_pts_sec": round(pts_list[idx], 6),
                "delta_sec": round(dt, 6),
                "expected_sec": round(frame_iv, 6),
                "error_ms": round(step_err * 1000.0, 3),
            })

    pts_continuity_ok = (non_monotonic_count == 0) and (max_pts_step_err <= max(0.005, frame_iv * 0.15))
    seam_ok = (max_seam_err <= 0.005) if seam_indices else True

    expected_frames = max(1, int(round(src_v_dur * float(target_fps))))
    frame_count_tol = max(2, int(math.ceil((frame_iv + 0.1) * float(target_fps))) + 1)
    frame_count_diff = actual_frame_count - expected_frames
    frame_count_ok = (
        actual_frame_count > 0
        and abs(frame_count_diff) <= frame_count_tol
        and (n_segs <= 1 or actual_frame_count >= (n_segs - 1) * frames_per_seg)
    )

    cumulative_drift_sec = 0.0
    if actual_frame_count >= 2:
        actual_span = pts_list[-1] - pts_list[0]
        expected_span = float(Fraction(actual_frame_count - 1, 1) / target_fps)
        cumulative_drift_sec = actual_span - expected_span
    cumulative_drift_ok = abs(cumulative_drift_sec) <= 0.005

    # 实际关键帧分布与 GOP 校验
    kf_pts = out_pkts["keyframes"]
    kf_indices: list[int] = []
    if kf_pts and pts_list:
        for kp in kf_pts:
            pos = bisect.bisect_left(pts_list, kp - 1e-4)
            if pos < len(pts_list) and abs(pts_list[pos] - kp) <= 1e-3:
                kf_indices.append(pos)
    kf_frame_gaps = [kf_indices[j + 1] - kf_indices[j] for j in range(len(kf_indices) - 1)]
    kf_sec_gaps = [round(kf_pts[j + 1] - kf_pts[j], 4) for j in range(len(kf_pts) - 1)]
    if kf_frame_gaps:
        max_kf_gap = max(kf_frame_gaps)
        min_kf_gap = min(kf_frame_gaps)
        med_kf_gap = statistics.median(kf_frame_gaps)
        # 容忍 1 帧编码器抖动或段尾短 GOP，关键是不超过目标 gop_size + 2（确保不是固定 -g 4 或超大 GOP）
        gop_effective = (max_kf_gap <= gop_size + 2) and (
            gop_size <= 6 or med_kf_gap >= max(4, gop_size * 0.5)
        )
    else:
        max_kf_gap = actual_frame_count
        min_kf_gap = actual_frame_count
        med_kf_gap = actual_frame_count
        gop_effective = (len(kf_pts) >= 1 and actual_frame_count <= gop_size + 2)

    all_passed = all([
        audio_dur_ok,
        video_dur_ok,
        v_first_ok,
        a_first_ok,
        rel_av_ok,
        pts_continuity_ok,
        seam_ok,
        frame_count_ok,
        cumulative_drift_ok,
    ])

    return {
        "src_audio_sec": round(src_a_dur, 4),
        "out_audio_sec": round(out_a_dur, 4),
        "audio_diff_sec": round(a_diff, 4),
        "src_video_sec": round(src_v_dur, 4),
        "out_video_sec": round(out_v_dur, 4),
        "video_diff_sec": round(v_diff, 4),
        "audio_duration_ok": audio_dur_ok,
        "video_duration_ok": video_dur_ok,
        "out_v_first_pts_sec": round(out_v_first, 6),
        "out_a_first_pts_sec": round(out_a_first, 6),
        "src_rel_av_start_sec": round(src_rel_av, 6),
        "out_rel_av_start_sec": round(out_rel_av, 6),
        "rel_av_start_diff_sec": round(rel_av_diff, 6),
        "v_first_pts_ok": v_first_ok,
        "a_first_pts_ok": a_first_ok,
        "rel_av_start_ok": rel_av_ok,
        "non_monotonic_pts_count": non_monotonic_count,
        "max_pts_step_error_ms": round(max_pts_step_err * 1000.0, 3),
        "pts_continuity_ok": pts_continuity_ok,
        "parallel_seam_count": len(seam_details),
        "max_seam_error_ms": round(max_seam_err * 1000.0, 3),
        "parallel_seams": seam_details,
        "parallel_seams_ok": seam_ok,
        "expected_frame_count": expected_frames,
        "actual_frame_count": actual_frame_count,
        "frame_count_diff": frame_count_diff,
        "frame_count_ok": frame_count_ok,
        "cumulative_drift_ms": round(cumulative_drift_sec * 1000.0, 3),
        "cumulative_drift_ok": cumulative_drift_ok,
        "gop_check": {
            "target_gop_frames": gop_size,
            "keyframe_count": len(kf_pts),
            "min_gap_frames": min_kf_gap,
            "median_gap_frames": med_kf_gap,
            "max_gap_frames": max_kf_gap,
            "median_gap_sec": round(statistics.median(kf_sec_gaps), 4) if kf_sec_gaps else None,
            "max_gap_sec": round(max(kf_sec_gaps), 4) if kf_sec_gaps else None,
            "gop_effective": gop_effective,
        },
        "passed": all_passed,
    }


def parallel_transcode_full_video(
    src_path: Path,
    info: dict,
    temp_dir: Path,
    num_workers: int = 0,
    sampling_mode: str = "dynamic",
    explicit_target_fps: str | float | None = None,
    forced_encoder: str = "auto",
) -> dict:
    """
    对整支视频执行【视频多进程并行分段压制 + 音频整轨挂回】，产出与原视频时间轴严格一致的代理视频。
    """
    t0 = time.time()
    pkt_info = info.get("_pkt_info") or inspect_video_packets(src_path)
    fps_plan = resolve_target_fps(info, sampling_mode=sampling_mode, explicit_target_fps=explicit_target_fps)
    target_fps: Fraction = fps_plan["target_fps_fraction"]
    fps_rat = fps_plan["target_fps_rational"]
    gop_size: int = fps_plan["gop_size"]
    timescale = choose_video_track_timescale(target_fps)

    v_duration = info.get("v_duration_sec") or info["duration_sec"]
    scale_filter, res_label = _build_scale_filter(info["width"], info["height"])
    copy_ok = info["audio_codec"] in MP4_COPY_AUDIO_CODECS
    aac_flags = ["-c:a", "aac", "-b:a", "96k"]

    logical_cores = cpu_count() or 4
    est_total_frames = max(1, int(math.floor(v_duration * float(target_fps))))
    if num_workers > 0:
        n_segs = num_workers
    else:
        n_segs = max(2, logical_cores // 2)
        n_segs = max(1, min(n_segs, max(1, int(v_duration // 15))))

    # 确保每段至少包含合理帧数且不越界
    min_frames_for_split = max(4, gop_size)
    while n_segs > 1 and est_total_frames < n_segs * min_frames_for_split:
        n_segs -= 1

    if n_segs <= 1:
        n_segs = 1
        frames_per_seg = est_total_frames
    else:
        raw_fps_seg = est_total_frames // n_segs
        # 优先将段长帧数对齐到 gop_size 的整数倍，使整片拼接后关键帧网格完全均匀、无短 GOP 接缝
        if raw_fps_seg >= gop_size * 2:
            frames_per_seg = (raw_fps_seg // gop_size) * gop_size
        else:
            frames_per_seg = max(1, raw_fps_seg)
        # 保证非末段总帧数严格小于估计总帧数（留足末段）
        while n_segs > 1 and (n_segs - 1) * frames_per_seg >= est_total_frames:
            n_segs -= 1

    seg_dur_frac = Fraction(frames_per_seg, 1) / target_fps

    # 关键帧保持原始流 PTS；-ss 换算为相对 format.start_time 的偏移
    fmt_start = float(info.get("fmt_start_time", 0.0))
    v_start = float(info.get("v_start_time", 0.0))
    if pkt_info["first_pts"] is not None and abs(pkt_info["first_pts"] - v_start) > 1e-4:
        v_start = pkt_info["first_pts"]
    keyframes = pkt_info["keyframes"]

    work_dir = temp_dir / "_parallel_encode"
    work_dir.mkdir(parents=True, exist_ok=True)
    out_full = temp_dir / "compressed_full.mp4"

    def run_pass(enc_flags: list[str]) -> tuple[bool, list[str], str, int]:
        pool_args = []
        seg_files = []
        for i in range(n_segs):
            start_frame = i * frames_per_seg
            t_rel = float(Fraction(start_frame, 1) / target_fps)
            t_abs = v_start + t_rel
            if i == 0:
                seek_before = 0.0
            else:
                # 回退至少 0.5 秒选关键帧，确保进入 fps 滤镜时始终包含覆盖段起点的活跃帧（兼容 B 帧与 VFR 静止帧）
                lead_target = t_abs - max(0.5, float(Fraction(2, 1) / target_fps))
                if keyframes and lead_target >= keyframes[0]:
                    k_pick = keyframe_before(keyframes, lead_target)
                    seek_before = max(0.0, k_pick - fmt_start)
                else:
                    seek_before = 0.0
            seg_out = str(work_dir / f"enc_{i:03d}.mp4")
            seg_files.append(seg_out)
            pool_args.append({
                "seg_idx": i,
                "video_path": str(src_path),
                "out_path": seg_out,
                "seek_before": seek_before,
                "start_frame": start_frame,
                "v_start_time": v_start,
                "fps_rational": fps_rat,
                "timescale": timescale,
                "frames": None if i == n_segs - 1 else frames_per_seg,
                "scale_filter": scale_filter,
                "enc_flags": enc_flags,
            })

        failed = []
        if n_segs == 1:
            r = _encode_parallel_worker(pool_args[0])
            if not r["ok"]:
                failed.append(r)
        else:
            with Pool(processes=n_segs) as pool:
                for res in pool.imap_unordered(_encode_parallel_worker, pool_args):
                    if not res["ok"]:
                        failed.append(res)

        retry_count = 0
        for attempt in range(1, 4):
            if not failed:
                break
            retry_count += 1
            still_failed = []
            for res in failed:
                idx = res["seg_idx"]
                time.sleep(2 * attempt)
                retry = _encode_parallel_worker(pool_args[idx])
                if not retry["ok"]:
                    still_failed.append(retry)
            failed = still_failed

        if failed:
            return False, seg_files, failed[0].get("error", "unknown encode error"), retry_count
        return True, seg_files, "", retry_count

    enc_candidates = detect_encoder_candidates(
        target_fps, forced_encoder=forced_encoder, sampling_mode=fps_plan["sampling_mode"]
    )
    enc_name = enc_candidates[0][0]
    used_fallback_cpu = False
    fallback_history: list[dict] = []
    ok = False
    seg_files: list[str] = []
    err_msg = ""
    nvenc_retries = 0

    for cand_idx, (cand_name, cand_flags) in enumerate(enc_candidates):
        enc_name = cand_name
        ok, seg_files, err_msg, retries = run_pass(cand_flags)
        nvenc_retries += retries
        if ok:
            if cand_idx > 0 and cand_name == "libx264":
                used_fallback_cpu = True
            break
        fallback_history.append({"encoder": cand_name, "error": err_msg[:300]})

    if not ok:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise RuntimeError(f"整片并行压制失败 ({enc_name}): {err_msg}")

    # ── 拼接视频段 + 整轨挂回原视频音频（保留原始音视频相对起点偏移）──
    concat_list = work_dir / "_concat_list.txt"
    with concat_list.open("w", encoding="utf-8") as f:
        for sf in seg_files:
            f.write(f"file '{Path(sf).as_posix()}'\n")

    v_delay_applied = max(0.0, v_start - fmt_start) if (v_start - fmt_start) > 0.001 else 0.0

    def mux(audio_flags: list[str]) -> subprocess.CompletedProcess:
        cmd = ["ffmpeg", "-y"]
        if v_delay_applied > 0.001:
            cmd += ["-itsoffset", f"{v_delay_applied:.6f}"]
        cmd += [
            "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-i", str(src_path),
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy",
            *audio_flags,
            "-movflags", "+faststart",
            str(out_full),
        ]
        return run_cmd(cmd, timeout=1800)

    audio_mode = "copy（整轨原样拷贝）"
    audio_copy_used = False
    res_mux = mux(["-c:a", "copy"]) if copy_ok else None
    if res_mux is not None and res_mux.returncode == 0 and out_full.is_file() and out_full.stat().st_size > 0:
        audio_copy_used = True
    else:
        audio_mode = "aac 96k（整轨转码兜底）"
        res_mux = mux(aac_flags)
    if res_mux.returncode != 0 or not out_full.is_file() or out_full.stat().st_size == 0:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise RuntimeError(f"拼接视频并挂回整轨音频失败: {res_mux.stderr[-400:]}")
    shutil.rmtree(work_dir, ignore_errors=True)

    # ── 强化版音视频时间轴硬校验 ──
    timeline_check = verify_compressed_timeline(
        src_path=src_path,
        out_full=out_full,
        src_info=info,
        target_fps=target_fps,
        gop_size=gop_size,
        n_segs=n_segs,
        frames_per_seg=frames_per_seg,
        v_delay_applied=v_delay_applied,
    )
    if not timeline_check["passed"]:
        raise RuntimeError(f"压缩视频时间轴与原视频不一致，拒绝继续: {json.dumps(timeline_check, ensure_ascii=False)}")

    new_info = probe_video(out_full, inspect_packets=False)
    elapsed = round(time.time() - t0, 3)

    src_bytes = int(info["size_bytes"])
    comp_bytes = int(new_info["size_bytes"])
    compression_ratio = round(comp_bytes / max(src_bytes, 1), 4)
    space_saved_pct = round((src_bytes - comp_bytes) / max(src_bytes, 1) * 100.0, 2)

    return {
        "applied": True,
        "reason": (
            f"全局预处理（{fps_plan['sampling_mode']} 模式）：视频并行压制为 {fps_plan['target_fps']:g} FPS "
            f"({fps_rat}, -g {gop_size}) / {res_label}、音频整轨挂回，再无损分段"
        ),
        "sampling_mode": fps_plan["sampling_mode"],
        "explicit_target_fps_override": fps_plan["explicit_target_fps_override"],
        "fps_resolution_reason": fps_plan["resolution_reason"],
        "source_is_vfr": fps_plan["source_is_vfr"],
        "source_fps": fps_plan["source_fps"],
        "source_fps_rational": fps_plan["source_fps_rational"],
        "target_fps": fps_plan["target_fps"],
        "target_fps_rational": fps_rat,
        "actual_output_fps": new_info["native_fps"],
        "actual_output_fps_rational": new_info["native_fps_rational"],
        "gop_size": gop_size,
        "video_track_timescale": timescale,
        "target_resolution": res_label,
        "actual_encoder": enc_name,
        "encoder": enc_name,
        "quality": describe_encoder_quality(enc_name, fps_plan["sampling_mode"]),
        "audio_mode": audio_mode,
        "audio_copy_used": audio_copy_used,
        "v_start_delay_preserved_sec": round(v_delay_applied, 6),
        "parallel_worker_count": n_segs,
        "parallel_segments": n_segs,
        "aligned_segment_sec": round(float(seg_dur_frac), 6),
        "frames_per_segment": frames_per_seg,
        "nvenc_retry_rounds": nvenc_retries,
        "fallback_history": fallback_history,
        "fallback_to_cpu": used_fallback_cpu,
        "timeline_check": timeline_check,
        "preprocessing_elapsed_seconds": elapsed,
        "elapsed_sec": elapsed,
        "compressed_path": str(out_full),
        "source_size_bytes": src_bytes,
        "compressed_size_bytes": comp_bytes,
        "compression_ratio": compression_ratio,
        "space_saved_percentage": space_saved_pct,
        "orig_size_mb": info["size_mb"],
        "compressed_size_mb": new_info["size_mb"],
        "size_saved_pct": round(space_saved_pct, 1),
        "average_video_bitrate": new_info["video_bit_rate_bps"],
        "average_video_bitrate_kbps": new_info["video_bit_rate_kbps"],
        "average_audio_bitrate": new_info["audio_bit_rate_bps"],
        "average_audio_bitrate_kbps": new_info["audio_bit_rate_kbps"],
        "compressed_info": new_info,
    }


def probe_clip_timing(clip_path: Path) -> dict:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_format",
        "-show_streams",
        "-of", "json",
        str(clip_path),
    ]
    res = run_cmd(cmd, timeout=30)
    if res.returncode != 0:
        raise RuntimeError(f"校验切片失败 {clip_path.name}: {res.stderr[-300:]}")
    data = json.loads(res.stdout)
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    v_s = next((s for s in streams if s.get("codec_type") == "video"), {})
    a_s = next((s for s in streams if s.get("codec_type") == "audio"), {})
    first_frames = probe_first_stream_frames(clip_path)

    v_start_stream = float(v_s.get("start_time") or 0.0)
    a_start_stream = float(a_s.get("start_time") or 0.0)
    v_first = first_frames["v_first_frame_pts"] if first_frames["v_first_frame_pts"] is not None else v_start_stream
    a_first = first_frames["a_first_frame_pts"] if first_frames["a_first_frame_pts"] is not None else a_start_stream
    size_bytes = clip_path.stat().st_size

    return {
        "duration_sec": round(float(fmt.get("duration") or 0.0), 4),
        "v_start_time": round(v_first, 6),
        "a_start_time": round(a_first, 6),
        "v_stream_start_time": round(v_start_stream, 6),
        "a_stream_start_time": round(a_start_stream, 6),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
    }


def plan_ownership_windows(duration: float, seg_sec: float, tail_merge_sec: float) -> list[tuple[float, float]]:
    if duration <= 0:
        return []
    windows: list[tuple[float, float]] = []
    cur = 0.0
    while cur < duration:
        nxt = min(duration, cur + seg_sec)
        remaining = duration - nxt
        if 0 < remaining <= tail_merge_sec:
            nxt = duration
        windows.append((round(cur, 3), round(nxt, 3)))
        cur = nxt
    return windows


def cut_segment_lossless(
    src_path: Path,
    out_path: Path,
    t_key: float,
    clip_end: float,
    info: dict,
    is_first_segment: bool = False,
    target_fps: Fraction | None = None,
    sampling_mode: str = "dynamic",
) -> dict:
    """
    从精确关键帧 t_key 无损切到 clip_end。
    - 默认纯 `-c copy`；若仅音频不兼容 MP4 则 `-c:v copy -c:a aac`；
    - 切分后实测片段首视频帧 PTS `clip_v_start_sec`，精确计算 `clip_offset_sec = t_key - clip_v_start_sec`
      （消除因提前抓取音频包导致的 10~20ms 系统性偏移）。
    """
    clip_dur = max(1.0, clip_end - t_key)
    v_ok = info["video_codec"] in MP4_COPY_VIDEO_CODECS
    a_ok = info["audio_codec"] in MP4_COPY_AUDIO_CODECS
    fmt_start = float(info.get("fmt_start_time", 0.0))
    # 相对文件起点的 seek 偏移，加 5ms 确保 input seek 精准命中 <= t_key+5ms 的关键帧 t_key（避免浮点向下落到前一个 GOP）
    rel_key = max(0.0, t_key - fmt_start)
    seek_arg = (rel_key + 0.005) if (not is_first_segment and rel_key > 0.0) else 0.0

    def run_compat_encode() -> str:
        tf = target_fps or parse_fps_fraction(info.get("native_fps_rational") or info.get("native_fps")) or DYNAMIC_MAX_FPS
        enc_name, enc_flags = detect_preferred_encoder(tf, sampling_mode=sampling_mode)
        audio_args = ["-c:a", "copy"] if a_ok else ["-c:a", "aac", "-b:a", "128k"]
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{rel_key:.6f}",
            "-i", str(src_path),
            "-t", f"{clip_dur:.6f}",
            "-map", "0:v:0",
            "-map", "0:a:0",
            *enc_flags,
            *audio_args,
            "-avoid_negative_ts", "make_zero",
            "-movflags", "+faststart",
            str(out_path),
        ]
        res = run_cmd(cmd, timeout=1800)
        if res.returncode != 0 and enc_name != "libx264":
            cpu_flags = build_encoder_flags("libx264", compute_gop_size(tf), sampling_mode=sampling_mode)
            cmd_cpu = [
                "ffmpeg", "-y",
                "-ss", f"{rel_key:.6f}",
                "-i", str(src_path),
                "-t", f"{clip_dur:.6f}",
                "-map", "0:v:0",
                "-map", "0:a:0",
                *cpu_flags,
                *audio_args,
                "-avoid_negative_ts", "make_zero",
                "-movflags", "+faststart",
                str(out_path),
            ]
            res2 = run_cmd(cmd_cpu, timeout=1800)
            if res2.returncode != 0:
                raise RuntimeError(f"兼容兜底转码失败: {res2.stderr[-400:]}")
            return "compat_fallback_libx264"
        if res.returncode != 0:
            raise RuntimeError(f"兼容兜底转码失败: {res.stderr[-400:]}")
        return f"compat_fallback_{enc_name}"

    if not v_ok:
        mode = run_compat_encode()
    else:
        audio_args = ["-c:a", "copy"] if a_ok else ["-c:a", "aac", "-b:a", "128k"]
        mode = "stream_copy" if a_ok else "video_copy_audio_aac"
        cmd = ["ffmpeg", "-y"]
        if not is_first_segment and seek_arg > 0.0:
            cmd += ["-ss", f"{seek_arg:.6f}"]
        cmd += [
            "-i", str(src_path),
            "-t", f"{clip_dur:.6f}",
            "-map", "0:v:0",
            "-map", "0:a:0",
            "-c:v", "copy",
            *audio_args,
            "-avoid_negative_ts", "make_zero",
            "-movflags", "+faststart",
            str(out_path),
        ]
        res = run_cmd(cmd, timeout=600)
        if res.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            mode = run_compat_encode()

    clip_meta = probe_clip_timing(out_path)
    # 关键帧在压缩全片中的绝对位置是 t_key，该帧在切片内的本地 PTS 是 clip_meta["v_start_time"]；
    # 因此切片本地时间 0.000 精确对应全片时间 (t_key - clip_v_start_time)！
    if is_first_segment:
        actual_offset = 0.0
    else:
        actual_offset = max(0.0, t_key - clip_meta["v_start_time"])

    return {
        "mode": mode,
        "clip_keyframe_sec": round(t_key, 6),
        "clip_offset_sec": round(actual_offset, 6),
        "clip_duration_sec": clip_meta["duration_sec"],
        "clip_v_start_sec": clip_meta["v_start_time"],
        "clip_a_start_sec": clip_meta["a_start_time"],
        "size_bytes": clip_meta["size_bytes"],
        "size_mb": clip_meta["size_mb"],
    }


def make_fps_probe(src_path: Path, temp_dir: Path, duration: float) -> dict:
    probe_start = 5.0 if duration > 12.0 else 0.0
    probe_dur = min(5.0, max(2.0, duration - probe_start))
    out_path = temp_dir / "fps_probe_5s.mp4"
    font = r"C\:/Windows/Fonts/arialbd.ttf"
    vf = (
        "scale=960:-2,"
        "drawbox=x=120:y=120:w=720:h=200:color=black@0.85:t=fill,"
        f"drawtext=fontfile='{font}':text='F%{{eif\\:n\\:d\\:3}}  T%{{pts\\:hms}}':"
        "x=150:y=185:fontsize=64:fontcolor=yellow"
    )
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{probe_start:.3f}",
        "-t", f"{probe_dur:.3f}",
        "-i", str(src_path),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
        "-c:a", "aac", "-b:a", "96k",
        "-movflags", "+faststart",
        str(out_path),
    ]
    res = run_cmd(cmd, timeout=120)
    if res.returncode != 0 or not out_path.is_file():
        raise RuntimeError(f"生成 FPS 探针视频失败: {res.stderr[-300:]}")
    return {
        "path": str(out_path),
        "duration_sec": round(probe_dur, 3),
        "size_bytes": out_path.stat().st_size,
        "size_mb": round(out_path.stat().st_size / (1024 * 1024), 2),
        "instruction": "使用 read_file 读取此 5 秒探针视频，读取画面黄色字样中的相邻帧号差 ΔF，真实视觉采样率 = 源视频原生FPS / ΔF。",
    }


def cleanup_temp_dir(temp_dir_str: str) -> dict:
    target = Path(temp_dir_str).resolve()
    sys_temp = Path(tempfile.gettempdir()).resolve()
    if not target.name.startswith("video_translator_") or sys_temp not in target.parents:
        raise ValueError(f"拒绝清理非本工具创建的临时目录: {target}")
    existed = target.exists()
    if existed:
        shutil.rmtree(target)
    if target.exists():
        raise RuntimeError(f"临时目录清理未完成，仍存在: {target}")
    return {
        "status": "cleaned",
        "temp_dir": str(target),
        "existed_before": existed,
        "exists_after": False,
    }


def format_chinese_summary(orig_info: dict, preprocess_report: dict, total_seg_bytes: int, total_segs: int) -> str:
    src_b = int(orig_info["size_bytes"])
    src_mb = src_b / 1_000_000
    src_mib = src_b / (1024 * 1024)
    seg_mb = total_seg_bytes / 1_000_000
    seg_mib = total_seg_bytes / (1024 * 1024)
    if not preprocess_report.get("applied"):
        return (
            f"[预处理统计] 已跳过压制预处理 | 原始文件: {src_mb:.2f} MB ({src_mib:.2f} MiB) | "
            f"分段数: {total_segs} | 分段合计: {seg_mb:.2f} MB ({seg_mib:.2f} MiB)"
        )
    comp_b = int(preprocess_report["compressed_size_bytes"])
    comp_mb = comp_b / 1_000_000
    comp_mib = comp_b / (1024 * 1024)
    saved_mb = (src_b - comp_b) / 1_000_000
    saved_mib = (src_b - comp_b) / (1024 * 1024)
    saved_pct = float(preprocess_report["space_saved_percentage"])
    return (
        f"[预处理统计] 模式: {preprocess_report['sampling_mode']} | "
        f"编码器: {preprocess_report['actual_encoder']} (并发 {preprocess_report['parallel_worker_count']} 段) | "
        f"帧率: 源 {preprocess_report['source_fps']} -> 目标 {preprocess_report['target_fps']} -> "
        f"实测 {preprocess_report['actual_output_fps']} FPS (GOP={preprocess_report['gop_size']}) | "
        f"原始: {src_mb:.2f} MB ({src_mib:.2f} MiB) -> 压制后: {comp_mb:.2f} MB ({comp_mib:.2f} MiB) | "
        f"节省: {saved_mb:.2f} MB ({saved_mib:.2f} MiB, {saved_pct:.2f}%) | "
        f"分段数: {total_segs}，分段合计: {seg_mb:.2f} MB ({seg_mib:.2f} MiB) | "
        f"耗时: {preprocess_report['preprocessing_elapsed_seconds']:.2f}s"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="video-translator 视频定位、双模式（dynamic/static）并行预处理与精确关键帧无损分段工具"
    )
    parser.add_argument("video", nargs="?", help="源视频完整路径或无后缀文件名（Downloads 优先）")
    parser.add_argument(
        "--sampling-mode",
        choices=("dynamic", "static"),
        default="dynamic",
        help="视频采样预处理模式：dynamic（默认，最高 24 FPS 动态抽帧代理）或 static（保留原 2 FPS 静态低流量方案）",
    )
    parser.add_argument(
        "--target-fps",
        type=str,
        default=None,
        help="显式指定目标帧率（支持整数/小数/分数如 24000/1001；优先级高于 --sampling-mode）",
    )
    parser.add_argument(
        "--encoder",
        choices=("auto", "hevc_nvenc", "h264_nvenc", "libx264"),
        default="auto",
        help="编码器选择（默认 auto：hevc_nvenc -> h264_nvenc -> libx264）",
    )
    parser.add_argument("--segment-sec", type=float, default=180.0, help="分段步长秒数（默认 180s / 3 分钟）")
    parser.add_argument("--overlap-sec", type=float, default=5.0, help="前后重叠秒数（默认 5s）")
    parser.add_argument("--tail-merge-sec", type=float, default=45.0, help="尾段不足该秒数则并入前段（默认 45s）")
    parser.add_argument("--direct-max-sec", type=float, default=210.0, help="不超过该时长且兼容直读时免分段（默认 210s）")
    parser.add_argument("--encode-workers", type=int, default=0, help="整片并行压制段数（默认 0=自动按逻辑核数/2；设为 1 即单进程串行）")
    parser.add_argument("--skip-preprocess", action="store_true", help="跳过压制预处理（仅调试或特殊高帧率需求时使用）")
    parser.add_argument("--make-fps-probe", action="store_true", help="基于原始源视频生成 5 秒帧号探针视频用于实测当前环境真实 FPS")
    parser.add_argument("--probe-only", action="store_true", help="仅定位视频并输出元数据与采样模式计划，不压制不切分")
    parser.add_argument("--cleanup", metavar="TEMP_DIR", help="彻底清理指定的临时目录")
    args = parser.parse_args()

    try:
        if args.cleanup:
            print(json.dumps(cleanup_temp_dir(args.cleanup), ensure_ascii=False, indent=2))
            return 0

        if not args.video:
            raise ValueError("必须提供源视频路径/文件名，或使用 --cleanup <temp_dir>")

        src_path, candidates = locate_video(args.video)
        if not src_path:
            raise FileNotFoundError(
                f"未在 Downloads / Desktop / 当前目录找到匹配的视频文件: {args.video}"
            )

        orig_info = probe_video(src_path, inspect_packets=True)
        fps_plan = resolve_target_fps(
            orig_info,
            sampling_mode=args.sampling_mode,
            explicit_target_fps=args.target_fps,
        )
        orig_info_public = {k: v for k, v in orig_info.items() if not k.startswith("_")}

        if args.probe_only:
            out = {
                "status": "probed",
                "video": orig_info_public,
                "will_preprocess_transcode": not args.skip_preprocess,
                "sampling_mode": fps_plan["sampling_mode"],
                "target_fps": fps_plan["target_fps"],
                "target_fps_rational": fps_plan["target_fps_rational"],
                "gop_size": fps_plan["gop_size"],
                "fps_resolution_reason": fps_plan["resolution_reason"],
                "candidates": candidates,
                "multiple_candidates": len(candidates) > 1,
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

        short_hash = hashlib.md5(str(src_path).encode("utf-8")).hexdigest()[:8]
        temp_dir = Path(tempfile.mkdtemp(prefix=f"video_translator_{short_hash}_"))
        try:
            return _run_pipeline(args, src_path, candidates, orig_info, orig_info_public, fps_plan, temp_dir)
        except Exception:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise
    except Exception as exc:
        err = {"status": "error", "error": str(exc)}
        print(json.dumps(err, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


def _run_pipeline(
    args: argparse.Namespace,
    src_path: Path,
    candidates: list[str],
    orig_info: dict,
    orig_info_public: dict,
    fps_plan: dict,
    temp_dir: Path,
) -> int:
        # ── 步骤 1（严格先整片并行压制，再分段）──
        if not args.skip_preprocess:
            prep_res = parallel_transcode_full_video(
                src_path=src_path,
                info=orig_info,
                temp_dir=temp_dir,
                num_workers=args.encode_workers,
                sampling_mode=args.sampling_mode,
                explicit_target_fps=args.target_fps,
                forced_encoder=args.encoder,
            )
            work_path = Path(prep_res["compressed_path"])
            work_info = prep_res["compressed_info"]
            preprocess_report = {k: v for k, v in prep_res.items() if k != "compressed_info"}
            effective_tf = fps_plan["target_fps_fraction"]
        else:
            work_path = src_path
            work_info = orig_info_public
            effective_tf = fps_plan["source_fps_fraction"]
            preprocess_report = {
                "applied": False,
                "sampling_mode": args.sampling_mode,
                "source_fps": fps_plan["source_fps"],
                "target_fps": fps_plan["source_fps"],
                "actual_output_fps": orig_info_public["native_fps"],
                "gop_size": None,
                "source_size_bytes": orig_info_public["size_bytes"],
                "compressed_size_bytes": orig_info_public["size_bytes"],
                "compression_ratio": 1.0,
                "space_saved_percentage": 0.0,
                "average_video_bitrate": orig_info_public["video_bit_rate_bps"],
                "average_audio_bitrate": orig_info_public["audio_bit_rate_bps"],
                "preprocessing_elapsed_seconds": 0.0,
                "actual_encoder": "none (skipped)",
                "parallel_worker_count": 0,
                "reason": "已显式指定 --skip-preprocess，跳过压制预处理",
            }

        # ── 步骤 2：对压制后的完整视频执行精确关键帧无损分段 ──
        duration = work_info["duration_sec"]
        # 除时长 <= direct_max_sec 外，同时保证直读文件体积 <= 90 MiB（低于原生 read_file 的 100 MB 上限）
        can_direct = (
            duration <= args.direct_max_sec
            and int(work_info.get("size_bytes", 0)) <= 90 * 1024 * 1024
            and work_info["ext"] == ".mp4"
            and work_info["video_codec"] in MP4_COPY_VIDEO_CODECS
            and work_info["audio_codec"] in MP4_COPY_AUDIO_CODECS
        )

        segments: list[dict] = []
        if can_direct:
            direct_meta = probe_clip_timing(work_path)
            segments.append({
                "seg_index": 0,
                "file_path": str(work_path),
                "is_source_direct": (work_path == src_path),
                "mode": "direct_no_split_after_preprocess" if preprocess_report["applied"] else "source_direct_no_split",
                "clip_keyframe_sec": 0.0,
                "clip_offset_sec": 0.0,
                "clip_duration_sec": direct_meta["duration_sec"],
                "clip_v_start_sec": direct_meta["v_start_time"],
                "clip_a_start_sec": direct_meta["a_start_time"],
                "own_start_sec": 0.0,
                "own_end_sec": duration,
                "pre_overlap_sec": 0.0,
                "post_overlap_sec": 0.0,
                "size_bytes": direct_meta["size_bytes"],
                "size_mb": direct_meta["size_mb"],
            })
        else:
            keyframes = get_keyframes(work_path)
            windows = plan_ownership_windows(duration, args.segment_sec, args.tail_merge_sec)

            for idx, (own_start, own_end) in enumerate(windows):
                desired_start = 0.0 if idx == 0 else max(0.0, own_start - args.overlap_sec)
                desired_end = duration if idx == len(windows) - 1 else min(duration, own_end + args.overlap_sec)
                t_key = (keyframes[0] if keyframes else 0.0) if idx == 0 else keyframe_before(keyframes, desired_start)

                out_clip = temp_dir / f"seg_{idx:03d}.mp4"
                cut_info = cut_segment_lossless(
                    src_path=work_path,
                    out_path=out_clip,
                    t_key=t_key,
                    clip_end=desired_end,
                    info=work_info,
                    is_first_segment=(idx == 0),
                    target_fps=effective_tf,
                    sampling_mode=args.sampling_mode,
                )
                segments.append({
                    "seg_index": idx,
                    "file_path": str(out_clip),
                    "is_source_direct": False,
                    "own_start_sec": own_start,
                    "own_end_sec": own_end,
                    "pre_overlap_sec": round(max(0.0, own_start - cut_info["clip_offset_sec"]), 4),
                    "post_overlap_sec": round(
                        max(0.0, (cut_info["clip_offset_sec"] + cut_info["clip_duration_sec"]) - own_end), 4
                    ),
                    **cut_info,
                })

        total_seg_bytes = sum(int(s.get("size_bytes", 0)) for s in segments)
        preprocess_report["total_segment_size_bytes"] = total_seg_bytes
        preprocess_report["total_segment_size_mb"] = round(total_seg_bytes / (1024 * 1024), 2)
        summary_zh = format_chinese_summary(orig_info_public, preprocess_report, total_seg_bytes, len(segments))
        preprocess_report["summary_zh"] = summary_zh

        # 探针视频始终基于【原始源视频 src_path】生成，绝不受预处理帧率干扰
        fps_probe = make_fps_probe(src_path, temp_dir, orig_info_public["duration_sec"]) if args.make_fps_probe else None

        stats = {
            "sampling_mode": preprocess_report.get("sampling_mode"),
            "source_fps": preprocess_report.get("source_fps"),
            "target_fps": preprocess_report.get("target_fps"),
            "actual_output_fps": preprocess_report.get("actual_output_fps"),
            "gop_size": preprocess_report.get("gop_size"),
            "source_size_bytes": preprocess_report.get("source_size_bytes"),
            "compressed_size_bytes": preprocess_report.get("compressed_size_bytes"),
            "compression_ratio": preprocess_report.get("compression_ratio"),
            "space_saved_percentage": preprocess_report.get("space_saved_percentage"),
            "average_video_bitrate": preprocess_report.get("average_video_bitrate"),
            "average_audio_bitrate": preprocess_report.get("average_audio_bitrate"),
            "total_segment_size_bytes": total_seg_bytes,
            "preprocessing_elapsed_seconds": preprocess_report.get("preprocessing_elapsed_seconds"),
            "actual_encoder": preprocess_report.get("actual_encoder"),
            "parallel_worker_count": preprocess_report.get("parallel_worker_count"),
            "summary_zh": summary_zh,
        }

        manifest = {
            "status": "ready",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "temp_dir": str(temp_dir),
            "manifest_path": str(temp_dir / "manifest.json"),
            "candidates": candidates,
            "multiple_candidates": len(candidates) > 1,
            "video": orig_info_public,
            "preprocess": preprocess_report,
            "stats": stats,
            "segmentation": {
                "requested_segment_sec": args.segment_sec,
                "overlap_sec": args.overlap_sec,
                "tail_merge_sec": args.tail_merge_sec,
                "total_segments": len(segments),
                "total_segment_size_bytes": total_seg_bytes,
            },
            "fps_probe": fps_probe,
            "segments": segments,
        }
        manifest_path = temp_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(summary_zh, file=sys.stderr)
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0


if __name__ == "__main__":
    sys.exit(main())
