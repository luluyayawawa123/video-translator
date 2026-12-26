#!/usr/bin/env python3
"""
test_video_preprocessing.py - video-translator 双模式预处理、参数优先级、动态 GOP、编码器回退、
分辨率策略、非零起点/不兼容音轨及清理安全回归测试（纯标准库 unittest）。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import prepare_video_segments as pvs  # noqa: E402


def _make_synth_video(
    out_path: Path,
    width: int = 320,
    height: int = 180,
    fps: str = "30",
    duration: float = 12.0,
    audio_codec: str = "aac",
    audio_bitrate: str = "96k",
    v_itsoffset: float = 0.0,
    a_itsoffset: float = 0.0,
) -> Path:
    cmd = ["ffmpeg", "-y", "-v", "error"]
    if v_itsoffset != 0.0:
        cmd += ["-itsoffset", f"{v_itsoffset:.3f}"]
    cmd += ["-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={duration}"]
    if a_itsoffset != 0.0:
        cmd += ["-itsoffset", f"{a_itsoffset:.3f}"]
    cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-bf", "0"]
    if audio_codec == "libopus":
        cmd += ["-c:a", "libopus", "-ar", "48000", "-b:a", "64k"]
    else:
        cmd += ["-c:a", audio_codec, "-b:a", audio_bitrate]
    cmd += [str(out_path)]
    subprocess.run(cmd, check=True, capture_output=True)
    return out_path


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class TestVideoPreprocessing(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vt_ut_prep_"))
        self.created_temp_dirs: list[Path] = []

    def tearDown(self):
        for d in self.created_temp_dirs:
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_cli(self, *cli_args: str) -> dict:
        cmd = [sys.executable, str(SCRIPTS_DIR / "prepare_video_segments.py"), *cli_args]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        if res.returncode != 0:
            self.fail(f"CLI 失败 (exit={res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        data = json.loads(res.stdout)
        if "temp_dir" in data and data["temp_dir"]:
            self.created_temp_dirs.append(Path(data["temp_dir"]))
        return data

    def test_01_parameter_priority_and_fps_rules(self):
        """校验默认 dynamic、static 预设、低帧率不补帧、--target-fps 最高优先级与动态 GOP。"""
        cases = [
            # (src_fps_str, mode, explicit_fps, expect_rational, expect_gop)
            ("60/1", "dynamic", None, "24/1", 48),
            ("30/1", "dynamic", None, "24/1", 48),
            ("30000/1001", "dynamic", None, "24/1", 48),
            ("25/1", "dynamic", None, "24/1", 48),
            ("24/1", "dynamic", None, "24/1", 48),
            ("24000/1001", "dynamic", None, "24000/1001", 48),
            ("15/1", "dynamic", None, "15/1", 30),
            ("10/1", "dynamic", None, "10/1", 20),
            ("2/1", "dynamic", None, "2/1", 4),
            ("60/1", "static", None, "2/1", 4),
            ("24/1", "static", None, "2/1", 4),
            ("1/1", "static", None, "1/1", 2),
            # 显式 --target-fps 高于 static 与 dynamic
            ("30/1", "static", "15", "15/1", 30),
            ("30/1", "dynamic", "5", "5/1", 10),
            ("30/1", "dynamic", "23.976", "24000/1001", 48),
        ]
        for src_rat, mode, exp_fps, want_rat, want_gop in cases:
            info = {"native_fps_rational": src_rat, "is_vfr": False}
            plan = pvs.resolve_target_fps(info, sampling_mode=mode, explicit_target_fps=exp_fps)
            self.assertEqual(plan["target_fps_rational"], want_rat, msg=f"case={src_rat},{mode},{exp_fps}")
            self.assertEqual(plan["gop_size"], want_gop, msg=f"gop case={src_rat},{mode},{exp_fps}")

    def test_02_encoders_hevc_h264_libx264_and_gop_effective(self):
        """实际验证双模式编码参数分档（dynamic: p7/cq28, p7/cq27, fast/crf24；static: p5/cq26, p5/cq23, fast/crf23）及实际 GOP 生效。"""
        # dynamic 动态模式新参数
        self.assertEqual(
            pvs.build_encoder_flags("hevc_nvenc", 48, sampling_mode="dynamic"),
            ["-c:v", "hevc_nvenc", "-preset", "p7", "-rc", "vbr", "-cq", "28", "-b:v", "0", "-bf", "0", "-g", "48", "-tag:v", "hvc1"],
        )
        self.assertEqual(
            pvs.build_encoder_flags("h264_nvenc", 48, sampling_mode="dynamic"),
            ["-c:v", "h264_nvenc", "-preset", "p7", "-rc", "vbr", "-cq", "27", "-b:v", "0", "-bf", "0", "-g", "48"],
        )
        self.assertEqual(
            pvs.build_encoder_flags("libx264", 48, sampling_mode="dynamic"),
            ["-c:v", "libx264", "-preset", "fast", "-crf", "24", "-bf", "0", "-g", "48"],
        )
        # static 静态模式保持原参数不变
        self.assertEqual(
            pvs.build_encoder_flags("hevc_nvenc", 4, sampling_mode="static"),
            ["-c:v", "hevc_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "26", "-b:v", "0", "-bf", "0", "-g", "4", "-tag:v", "hvc1"],
        )
        self.assertEqual(
            pvs.build_encoder_flags("h264_nvenc", 4, sampling_mode="static"),
            ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "23", "-b:v", "0", "-bf", "0", "-g", "4"],
        )
        self.assertEqual(
            pvs.build_encoder_flags("libx264", 4, sampling_mode="static"),
            ["-c:v", "libx264", "-preset", "fast", "-crf", "23", "-bf", "0", "-g", "4"],
        )
        expected_dynamic_quality = {
            "hevc_nvenc": "cq 28 (preset p7)",
            "h264_nvenc": "cq 27 (preset p7)",
            "libx264": "crf 24 (preset fast)",
        }
        expected_static_quality = {
            "hevc_nvenc": "cq 26 (preset p5)",
            "h264_nvenc": "cq 23 (preset p5)",
            "libx264": "crf 23 (preset fast)",
        }
        src = _make_synth_video(self.tmp / "enc_test_30fps.mp4", width=640, height=360, fps="30", duration=16.0)
        orig_hash = _sha256(src)
        avail = pvs._get_available_encoders()

        for enc in ("hevc_nvenc", "h264_nvenc", "libx264"):
            if enc not in avail:
                continue
            mf = self._run_cli(str(src), "--sampling-mode", "dynamic", "--encoder", enc, "--encode-workers", "2")
            prep = mf["preprocess"]
            self.assertEqual(prep["actual_encoder"], enc)
            self.assertEqual(prep["quality"], expected_dynamic_quality[enc])
            self.assertEqual(prep["sampling_mode"], "dynamic")
            self.assertEqual(prep["target_fps_rational"], "24/1")
            self.assertEqual(prep["actual_output_fps"], 24.0)
            self.assertEqual(prep["gop_size"], 48)
            self.assertTrue(prep["timeline_check"]["passed"])
            self.assertTrue(prep["timeline_check"]["gop_check"]["gop_effective"])
            self.assertLessEqual(prep["timeline_check"]["gop_check"]["max_gap_frames"], 50)
            self.assertGreaterEqual(prep["timeline_check"]["gop_check"]["median_gap_frames"], 24)
            # 确认统计字段齐全
            for req_key in (
                "sampling_mode", "source_fps", "target_fps", "actual_output_fps", "gop_size",
                "source_size_bytes", "compressed_size_bytes", "compression_ratio", "space_saved_percentage",
                "average_video_bitrate", "average_audio_bitrate", "total_segment_size_bytes",
                "preprocessing_elapsed_seconds", "actual_encoder", "parallel_worker_count",
            ):
                self.assertIn(req_key, mf["stats"], msg=f"missing stats key: {req_key}")

            # 同步验证 static 模式保持旧参数
            mf_s = self._run_cli(str(src), "--sampling-mode", "static", "--encoder", enc, "--encode-workers", "1")
            self.assertEqual(mf_s["preprocess"]["quality"], expected_static_quality[enc])
            self.assertEqual(mf_s["preprocess"]["gop_size"], 4)
            self.assertTrue(mf_s["preprocess"]["timeline_check"]["passed"])

        # 确认原始源视频字节级零改动
        self.assertEqual(_sha256(src), orig_hash)

    def test_03_resolution_landscape_portrait_and_no_upscale(self):
        """验证横屏 1080p->720p、竖屏 1080x1920->720x1280、低分辨率 480x270 不放大且保持宽高比。"""
        cases = [
            ("land_1080p.mp4", 1920, 1080, 1280, 720),
            ("port_1080p.mp4", 1080, 1920, 720, 1280),
            ("low_270p.mp4", 480, 270, 480, 270),
        ]
        for fname, sw, sh, ew, eh in cases:
            src = _make_synth_video(self.tmp / fname, width=sw, height=sh, fps="24", duration=6.0)
            mf = self._run_cli(str(src), "--encoder", "libx264", "--encode-workers", "1")
            comp_info = pvs.probe_video(Path(mf["preprocess"]["compressed_path"]))
            self.assertEqual((comp_info["width"], comp_info["height"]), (ew, eh), msg=fname)

    def test_04_opus_audio_fallback_and_exclude_burned_copies(self):
        """验证不兼容 MP4 的 Opus 音轨自动兜底整轨 AAC 96k，并验证排除 _hevc_/_h264_/_burned 副本。"""
        src = _make_synth_video(self.tmp / "opus_src.mkv", width=320, height=180, fps="24", duration=8.0, audio_codec="libopus")
        mf = self._run_cli(str(src), "--encoder", "libx264", "--encode-workers", "1")
        self.assertFalse(mf["preprocess"]["audio_copy_used"])
        self.assertIn("aac 96k", mf["preprocess"]["audio_mode"])
        self.assertTrue(mf["preprocess"]["timeline_check"]["passed"])

        self.assertTrue(pvs.is_burned_output("demo_hevc_双语"))
        self.assertTrue(pvs.is_burned_output("demo_h264_720p"))
        self.assertTrue(pvs.is_burned_output("demo_burned"))
        self.assertFalse(pvs.is_burned_output("为什么阈值跑要放慢？"))

    def test_05_nvenc_retry_backoff_and_encoder_fallback_chain(self):
        """验证 NVENC 并发失败退避重试及 hevc_nvenc -> h264_nvenc -> libx264 回退链逻辑。"""
        src = _make_synth_video(self.tmp / "fallback_src.mp4", width=320, height=180, fps="24", duration=6.0)
        info = pvs.probe_video(src, inspect_packets=True)
        out_dir = Path(tempfile.mkdtemp(prefix="video_translator_ut_fb_"))
        self.created_temp_dirs.append(out_dir)

        real_worker = pvs._encode_parallel_worker
        calls: list[str] = []

        def flaky_worker(w_args: dict) -> dict:
            enc_idx = w_args["enc_flags"].index("-c:v") + 1
            enc_name = w_args["enc_flags"][enc_idx]
            calls.append(enc_name)
            if enc_name in ("hevc_nvenc", "h264_nvenc"):
                return {"ok": False, "seg_idx": w_args["seg_idx"], "out_path": w_args["out_path"], "error": "simulated NVENC busy"}
            return real_worker(w_args)

        with mock.patch.object(pvs, "_encode_parallel_worker", side_effect=flaky_worker), \
             mock.patch.object(pvs.time, "sleep", return_value=None):
            res = pvs.parallel_transcode_full_video(
                src_path=src, info=info, temp_dir=out_dir, num_workers=1,
                sampling_mode="dynamic", forced_encoder="auto",
            )
        self.assertEqual(res["actual_encoder"], "libx264")
        self.assertTrue(res["fallback_to_cpu"])
        self.assertGreaterEqual(res["nvenc_retry_rounds"], 3)
        self.assertIn("libx264", calls)
        self.assertTrue(res["timeline_check"]["passed"])

    def test_06_cleanup_and_safety_guard(self):
        """验证 --cleanup 正常清理且零残留，并拒绝删除非 video_translator_ 临时目录。"""
        td = Path(tempfile.mkdtemp(prefix="video_translator_ut_cln_"))
        (td / "dummy.txt").write_text("x", encoding="utf-8")
        res = self._run_cli("--cleanup", str(td))
        self.assertEqual(res["status"], "cleaned")
        self.assertFalse(res["exists_after"])
        self.assertFalse(td.exists())

        with self.assertRaises(ValueError):
            pvs.cleanup_temp_dir(str(self.tmp))

    def test_07_error_auto_cleanup_no_orphan_temp_dir(self):
        """验证运行期异常时自动清理刚创建的临时目录，绝不遗留孤儿 video_translator_* 目录。"""
        src = _make_synth_video(self.tmp / "err_clean.mp4", width=320, height=180, fps="24", duration=4.0)
        sys_temp = Path(tempfile.gettempdir())
        before = {p.name for p in sys_temp.glob("video_translator_*")}
        # 故意注入非法 --target-fps 或在运行期模拟失败
        cmd = [sys.executable, str(SCRIPTS_DIR / "prepare_video_segments.py"), str(src), "--target-fps", "-5"]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertNotEqual(res.returncode, 0)
        after = {p.name for p in sys_temp.glob("video_translator_*")}
        self.assertEqual(after - before, set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
