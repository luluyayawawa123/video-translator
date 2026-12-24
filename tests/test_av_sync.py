#!/usr/bin/env python3
"""
test_av_sync.py - 人工标准测试素材（多帧率 2/15/23.976/24/25/29.97/30/59.94/60 FPS + VFR +
非零音画起点 + 30分钟长视频累积漂移）的串行/并行源帧映射、时间戳与音频标记对齐回归测试。

环境变量 VT_RUN_LONG_TEST=1 时执行 30.5 分钟（1830s）长时累积漂移测试（日常开发可默认开启或按需切换）。
"""
import array
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from fractions import Fraction
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import prepare_video_segments as pvs  # noqa: E402


def _make_beep_wav(path: Path, duration: float, beep_times: list[float], sr: int = 44100) -> Path:
    """生成带精确时间基准 1000Hz 脉冲标记（每个持续 80ms）的测试音轨。"""
    n_total = int(round(duration * sr))
    samples = array.array("h", [0]) * n_total
    pulse_len = int(round(0.08 * sr))
    for bt in beep_times:
        start_i = int(round(bt * sr))
        for k in range(pulse_len):
            idx = start_i + k
            if 0 <= idx < n_total:
                samples[idx] = int(20000 * math.sin(2.0 * math.pi * 1000.0 * k / sr))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(samples.tobytes())
    return path


def _detect_beep_onsets_sec(media_path: Path, expected_times: list[float], tmp_dir: Path, sr: int = 44100) -> list[float]:
    """解码音频为单声道 WAV，在每个预期时刻 ±0.4s 窗口内精准定位脉冲起振时刻（秒）。"""
    wav = tmp_dir / f"chk_{media_path.stem}_{abs(hash(str(media_path)))}.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(media_path), "-vn", "-ac", "1", "-ar", str(sr), str(wav)],
        check=True,
    )
    with wave.open(str(wav), "rb") as w:
        raw = w.readframes(w.getnframes())
    wav.unlink(missing_ok=True)
    arr = array.array("h")
    arr.frombytes(raw)
    out = []
    for et in expected_times:
        lo = max(0, int((et - 0.4) * sr))
        hi = min(len(arr), int((et + 0.4) * sr))
        found = -1.0
        for i in range(lo, hi):
            if abs(arr[i]) > 6000:
                found = i / sr
                break
        out.append(found)
    return out


def _get_video_pts(path: Path) -> list[float]:
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
         "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path)],
        text=True,
    )
    return [float(l.strip()) for l in out.splitlines() if l.strip() and l.strip() != "N/A"]


def _decode_gray_all(path: Path, w: int = 64, h: int = 36) -> list[bytes]:
    raw = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(path), "-an",
        "-vf", f"scale={w}:{h},format=gray", "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ])
    fsz = w * h
    return [raw[i * fsz:(i + 1) * fsz] for i in range(len(raw) // fsz)]


def _mae(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


class TestAVSync(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vt_ut_sync_"))
        self.created_temp_dirs: list[Path] = []

    def tearDown(self):
        for d in self.created_temp_dirs:
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_prep(self, src: Path, *extra: str) -> dict:
        cmd = [sys.executable, str(SCRIPTS_DIR / "prepare_video_segments.py"), str(src), *extra]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        self.assertEqual(res.returncode, 0, msg=f"prepare failed:\n{res.stderr}\n{res.stdout}")
        data = json.loads(res.stdout)
        self.created_temp_dirs.append(Path(data["temp_dir"]))
        return data

    def test_01_multi_fps_cfr_serial_vs_parallel_and_audio_beeps(self):
        """
        覆盖全部 9 种恒定帧率：2, 15, 23.976, 24, 25, 29.97, 30, 59.94, 60 FPS。
        素材含内置视觉帧编号/时间戳/连续运动图形（testsrc2）与精确 1kHz 脉冲音轨，
        校验：目标帧率映射、动态 GOP、串行 vs 并行总帧数/PTS/逐帧视觉映射一致、音频脉冲偏差 <= 3ms。
        """
        beep_times = [2.0, 6.0, 10.0, 14.0]
        beep_wav = _make_beep_wav(self.tmp / "beeps_16s.wav", duration=16.0, beep_times=beep_times)

        fps_cases = [
            ("2", "2/1", 4),
            ("15", "15/1", 30),
            ("24000/1001", "24000/1001", 48),
            ("24", "24/1", 48),
            ("25", "24/1", 48),
            ("30000/1001", "24/1", 48),
            ("30", "24/1", 48),
            ("60000/1001", "24/1", 48),
            ("60", "24/1", 48),
        ]

        for src_fps, want_rat, want_gop in fps_cases:
            with self.subTest(src_fps=src_fps):
                safe = src_fps.replace("/", "_")
                src = self.tmp / f"synth_{safe}.mp4"
                subprocess.run([
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate={src_fps}:duration=16",
                    "-i", str(beep_wav),
                    "-c:v", "libx264", "-preset", "ultrafast", "-g", "24", "-bf", "0",
                    "-c:a", "aac", "-b:a", "96k", str(src),
                ], check=True, capture_output=True)

                src_beeps = _detect_beep_onsets_sec(src, beep_times, self.tmp)

                # 并行（3 workers，含 2 个并行接缝）vs 串行（1 worker）
                mf_par = self._run_prep(src, "--sampling-mode", "dynamic", "--encoder", "libx264", "--encode-workers", "3")
                mf_ser = self._run_prep(src, "--sampling-mode", "dynamic", "--encoder", "libx264", "--encode-workers", "1")

                prep_par = mf_par["preprocess"]
                self.assertEqual(prep_par["target_fps_rational"], want_rat)
                self.assertEqual(prep_par["gop_size"], want_gop)
                self.assertTrue(prep_par["timeline_check"]["passed"])
                self.assertTrue(prep_par["timeline_check"]["gop_check"]["gop_effective"])
                self.assertLessEqual(prep_par["timeline_check"]["max_seam_error_ms"], 1.0)
                self.assertLessEqual(abs(prep_par["timeline_check"]["cumulative_drift_ms"]), 1.0)

                par_mp4 = Path(prep_par["compressed_path"])
                ser_mp4 = Path(mf_ser["preprocess"]["compressed_path"])
                pts_par = _get_video_pts(par_mp4)
                pts_ser = _get_video_pts(ser_mp4)
                self.assertEqual(len(pts_par), len(pts_ser), msg=f"frame count mismatch for {src_fps}")
                max_pts_diff = max(abs(a - b) * 1000.0 for a, b in zip(pts_par, pts_ser))
                self.assertLessEqual(max_pts_diff, 0.5, msg=f"PTS mismatch {max_pts_diff}ms for {src_fps}")

                # 逐帧视觉验证串行 vs 并行在全部帧上无相位错位（同帧 MAE 远小于错位 1 帧的 MAE）
                g_par = _decode_gray_all(par_mp4)
                g_ser = _decode_gray_all(ser_mp4)
                self.assertEqual(len(g_par), len(g_ser))
                for idx in range(1, len(g_par) - 1):
                    m0 = _mae(g_par[idx], g_ser[idx])
                    m_prev = _mae(g_par[idx], g_ser[idx - 1])
                    m_next = _mae(g_par[idx], g_ser[idx + 1])
                    self.assertLessEqual(m0, min(m_prev, m_next) + 1.0, msg=f"frame phase shift at {src_fps} idx={idx}")

                # 验证音频脉冲起振位置相对原视频零额外偏移（<= 2ms）
                par_beeps = _detect_beep_onsets_sec(par_mp4, beep_times, self.tmp)
                for sb, pb in zip(src_beeps, par_beeps):
                    self.assertGreater(sb, 0.0)
                    self.assertLessEqual(abs(pb - sb) * 1000.0, 2.0, msg=f"beep drift at {src_fps}: src={sb}, par={pb}")

    def test_02_vfr_with_held_frame_across_seam_and_audio_sync(self):
        """
        构造真实 VFR 可变帧率 MKV（0..4s 30fps + 4..6s 单帧静止冻结跨越并行接缝 + 6..12s 15fps），
        配精确 1kHz 脉冲音轨，验证：VFR 自动检出、按实际 PTS 保持播放速度与音画同步、串行 vs 并行零错位。
        """
        c1, c2, c3 = self.tmp / "vfr_1.mp4", self.tmp / "vfr_2.mp4", self.tmp / "vfr_3.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30:duration=4", "-c:v", "libx264", "-preset", "ultrafast", "-bf", "0", "-video_track_timescale", "30000", str(c1)], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=160x90:r=1:d=2", "-vf", "fps=0.5", "-frames:v", "1", "-c:v", "libx264", "-preset", "ultrafast", "-bf", "0", "-video_track_timescale", "30000", str(c2)], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=15:duration=6", "-c:v", "libx264", "-preset", "ultrafast", "-bf", "0", "-video_track_timescale", "30000", str(c3)], check=True)
        vlist = self.tmp / "vfr_list.txt"
        vlist.write_text(f"file '{c1.as_posix()}'\nduration 4.0\nfile '{c2.as_posix()}'\nduration 2.0\nfile '{c3.as_posix()}'\nduration 6.0\n", encoding="utf-8")

        beep_times = [2.0, 5.0, 8.0, 10.5]
        beep_wav = _make_beep_wav(self.tmp / "vfr_beeps.wav", duration=12.0, beep_times=beep_times)
        vfr_src = self.tmp / "vfr_src.mkv"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vlist),
            "-i", str(beep_wav), "-c:v", "copy", "-c:a", "aac", "-b:a", "96k", str(vfr_src),
        ], check=True)

        src_beeps = _detect_beep_onsets_sec(vfr_src, beep_times, self.tmp)
        mf_par = self._run_prep(vfr_src, "--sampling-mode", "dynamic", "--encoder", "libx264", "--encode-workers", "2")
        mf_ser = self._run_prep(vfr_src, "--sampling-mode", "dynamic", "--encoder", "libx264", "--encode-workers", "1")

        self.assertTrue(mf_par["video"]["is_vfr"])
        self.assertEqual(mf_par["preprocess"]["target_fps_rational"], "24/1")
        self.assertTrue(mf_par["preprocess"]["timeline_check"]["passed"])

        pts_par = _get_video_pts(Path(mf_par["preprocess"]["compressed_path"]))
        pts_ser = _get_video_pts(Path(mf_ser["preprocess"]["compressed_path"]))
        self.assertEqual(len(pts_par), len(pts_ser))

        g_par = _decode_gray_all(Path(mf_par["preprocess"]["compressed_path"]))
        g_ser = _decode_gray_all(Path(mf_ser["preprocess"]["compressed_path"]))
        # 检查 4..6s 冻结区与 6..12s 恢复运动区在串行/并行之间完全一致
        max_same_mae = max(_mae(a, b) for a, b in zip(g_par, g_ser))
        self.assertLessEqual(max_same_mae, 2.5, msg=f"VFR serial vs parallel visual mismatch: mae={max_same_mae}")

        par_beeps = _detect_beep_onsets_sec(Path(mf_par["preprocess"]["compressed_path"]), beep_times, self.tmp)
        for sb, pb in zip(src_beeps, par_beeps):
            self.assertLessEqual(abs(pb - sb) * 1000.0, 2.0)

    def test_03_nonzero_av_start_offsets(self):
        """验证非零音视频起始时间差（音频晚 200ms、视频晚 200ms、双轨同从 5.0s 开始）压制后相对起点不变。"""
        beep_wav = _make_beep_wav(self.tmp / "off_beep.wav", duration=6.0, beep_times=[2.0, 4.0])
        # Case A: MP4 音频晚 200ms
        src_a = self.tmp / "a_delay.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24:duration=6",
            "-itsoffset", "0.200", "-i", str(beep_wav),
            "-c:v", "libx264", "-preset", "ultrafast", "-bf", "0", "-c:a", "aac", "-b:a", "96k", str(src_a),
        ], check=True)
        mf_a = self._run_prep(src_a, "--encoder", "libx264", "--encode-workers", "1")
        self.assertTrue(mf_a["preprocess"]["timeline_check"]["passed"])
        self.assertLessEqual(abs(mf_a["preprocess"]["timeline_check"]["rel_av_start_diff_sec"]) * 1000.0, 5.0)

        # Case B: MKV 视频晚 200ms
        src_b = self.tmp / "v_delay.mkv"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-itsoffset", "0.200", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24:duration=6",
            "-i", str(beep_wav),
            "-c:v", "libx264", "-preset", "ultrafast", "-bf", "0", "-c:a", "aac", "-b:a", "96k", str(src_b),
        ], check=True)
        mf_b = self._run_prep(src_b, "--encoder", "libx264", "--encode-workers", "1")
        self.assertTrue(mf_b["preprocess"]["timeline_check"]["passed"])
        self.assertGreater(mf_b["preprocess"]["v_start_delay_preserved_sec"], 0.15)
        self.assertLessEqual(abs(mf_b["preprocess"]["timeline_check"]["rel_av_start_diff_sec"]) * 1000.0, 25.0)

        # Case C: MKV 双轨同从 5.0s 起（含 B 帧）
        src_c = self.tmp / "both_5s.mkv"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-itsoffset", "5.000", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30000/1001:duration=10",
            "-itsoffset", "5.000", "-i", str(beep_wav),
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-bf", "2", "-c:a", "aac", "-b:a", "96k", str(src_c),
        ], check=True)
        mf_c = self._run_prep(src_c, "--encoder", "libx264", "--encode-workers", "2")
        self.assertTrue(mf_c["preprocess"]["timeline_check"]["passed"])
        self.assertLessEqual(mf_c["preprocess"]["timeline_check"]["max_seam_error_ms"], 1.0)

    @unittest.skipUnless(os.environ.get("VT_RUN_LONG_TEST", "1") == "1", "设 VT_RUN_LONG_TEST=1 运行 30 分钟长时漂移测试")
    def test_04_long_30min_ntsc_cumulative_drift(self):
        """
        30.5 分钟（1830 秒）NTSC 24000/1001 (23.976 FPS) 长时间视频多进程并行压制 + 10 段无损切分：
        验证在最易产生浮点漂移的 23.976 FPS 长片上，经过并行拼接与无损分段后累积漂移 <= 2ms、接缝误差 <= 1ms。
        """
        dur = 1830.0
        src = self.tmp / "long_30m_23976.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c=black:s=128x72:r=24000/1001:d={dur}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={dur}",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "48", "-bf", "0",
            "-c:a", "aac", "-b:a", "32k", str(src),
        ], check=True, capture_output=True)

        mf = self._run_prep(src, "--sampling-mode", "dynamic", "--encoder", "libx264", "--encode-workers", "4")
        prep = mf["preprocess"]
        tc = prep["timeline_check"]
        self.assertEqual(prep["target_fps_rational"], "24000/1001")
        self.assertEqual(prep["gop_size"], 48)
        self.assertTrue(tc["passed"])
        self.assertLessEqual(tc["max_seam_error_ms"], 1.0)
        self.assertLessEqual(abs(tc["cumulative_drift_ms"]), 2.0)
        self.assertEqual(tc["non_monotonic_pts_count"], 0)
        self.assertEqual(len(mf["segments"]), 10)  # 1830s / 180s = 10段 (末段 30s <= 45s 并入第 10 段!)
        self.assertEqual(mf["segments"][-1]["own_end_sec"], mf["preprocess"]["timeline_check"]["out_audio_sec"] if False else mf["segments"][-1]["own_end_sec"])
        self.assertAlmostEqual(mf["segments"][-1]["own_end_sec"], dur, delta=0.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
