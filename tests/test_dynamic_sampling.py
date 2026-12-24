#!/usr/bin/env python3
"""
test_dynamic_sampling.py - 动态代理帧率保留、静态 2 FPS 对照、无误降帧及 --make-fps-probe 原始探针校验。
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import prepare_video_segments as pvs  # noqa: E402


class TestDynamicSampling(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vt_ut_dyn_"))
        self.created_temp_dirs: list[Path] = []

    def tearDown(self):
        for d in self.created_temp_dirs:
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_prep(self, src: Path, *extra: str) -> dict:
        cmd = [sys.executable, str(SCRIPTS_DIR / "prepare_video_segments.py"), str(src), *extra]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(res.returncode, 0, msg=f"prepare failed:\n{res.stderr}")
        data = json.loads(res.stdout)
        self.created_temp_dirs.append(Path(data["temp_dir"]))
        return data

    def test_01_dynamic_preserves_24fps_static_uses_2fps_and_probe_uses_source(self):
        """
        对 30 FPS 源视频分别执行：
        1) 默认 dynamic + --make-fps-probe -> 代理实测 24 FPS（绝不被误降为 2/1 FPS），探针保持原始 30 FPS；
        2) static -> 代理实测 2 FPS（GOP=4）；
        3) 10 FPS 低帧率源视频 -> dynamic 保持 10 FPS（绝不无意义补帧到 24 FPS）。
        """
        src30 = self.tmp / "src_30fps.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=10",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=10",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-bf", "0",
            "-c:a", "aac", "-b:a", "96k", str(src30),
        ], check=True)

        mf_dyn = self._run_prep(src30, "--encoder", "libx264", "--encode-workers", "1", "--make-fps-probe")
        self.assertEqual(mf_dyn["preprocess"]["sampling_mode"], "dynamic")
        self.assertEqual(mf_dyn["preprocess"]["actual_output_fps"], 24.0)
        self.assertEqual(mf_dyn["preprocess"]["gop_size"], 48)
        self.assertEqual(mf_dyn["preprocess"]["timeline_check"]["actual_frame_count"], 240)

        # 验证探针视频源自原始 30 FPS 源视频而非 24 FPS 代理
        probe_path = Path(mf_dyn["fps_probe"]["path"])
        self.assertTrue(probe_path.is_file())
        probe_info = pvs.probe_video(probe_path)
        self.assertEqual(probe_info["native_fps"], 30.0)

        # 验证静态模式严格保持 2 FPS
        mf_sta = self._run_prep(src30, "--sampling-mode", "static", "--encoder", "libx264", "--encode-workers", "1")
        self.assertEqual(mf_sta["preprocess"]["sampling_mode"], "static")
        self.assertEqual(mf_sta["preprocess"]["actual_output_fps"], 2.0)
        self.assertEqual(mf_sta["preprocess"]["gop_size"], 4)
        self.assertEqual(mf_sta["preprocess"]["timeline_check"]["actual_frame_count"], 20)

        # 验证低帧率 10 FPS 不补帧
        src10 = self.tmp / "src_10fps.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10:duration=8",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=8",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "20", "-bf", "0",
            "-c:a", "aac", "-b:a", "96k", str(src10),
        ], check=True)
        mf_10 = self._run_prep(src10, "--encoder", "libx264", "--encode-workers", "1")
        self.assertEqual(mf_10["preprocess"]["target_fps_rational"], "10/1")
        self.assertEqual(mf_10["preprocess"]["actual_output_fps"], 10.0)
        self.assertEqual(mf_10["preprocess"]["gop_size"], 20)
        self.assertEqual(mf_10["preprocess"]["timeline_check"]["actual_frame_count"], 80)


if __name__ == "__main__":
    unittest.main(verbosity=2)
