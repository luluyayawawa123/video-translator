#!/usr/bin/env python3
"""
test_segment_timeline.py - 无损分段边界（179~361s 与多段长视频）、Overlap、clip_offset_sec
以及跨边界模拟字幕完整时间轴还原与去重专项回归测试（数学还原误差 <= 1ms）。
"""
import json
import re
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

import merge_transcript_segments as mts  # noqa: E402
import prepare_video_segments as pvs  # noqa: E402


def _parse_srt(srt_text: str) -> list[dict]:
    blocks = [b.strip() for b in re.split(r"\n\n+", srt_text.strip()) if b.strip()]
    out = []
    for b in blocks:
        lines = b.splitlines()
        idx = int(lines[0].strip())
        s_str, e_str = [x.strip() for x in lines[1].split("-->")]
        text = " ".join(lines[2:]).strip()
        out.append({
            "id": idx,
            "start": mts.parse_time_to_sec(s_str),
            "end": mts.parse_time_to_sec(e_str),
            "text": text,
        })
    return out


class TestSegmentTimeline(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vt_ut_seg_"))
        self.created_temp_dirs: list[Path] = []

    def tearDown(self):
        for d in self.created_temp_dirs:
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_boundary_duration_window_planning(self):
        """覆盖 179/180/181、209/210/211、224/225/226、359/360/361 及长视频分段归属规划。"""
        # direct_max_sec = 210s：<= 210s 免切分，> 210s 按 180s 步长 + <=45s 尾片合并（180+45=225！）
        cases = [
            (179.0, True, [(0.0, 179.0)]),
            (180.0, True, [(0.0, 180.0)]),
            (181.0, True, [(0.0, 181.0)]),
            (209.0, True, [(0.0, 209.0)]),
            (210.0, True, [(0.0, 210.0)]),
            (211.0, False, [(0.0, 211.0)]),         # 211 - 180 = 31 <= 45 -> 尾片并入首段
            (224.0, False, [(0.0, 224.0)]),         # 224 - 180 = 44 <= 45 -> 并入首段
            (225.0, False, [(0.0, 225.0)]),         # 225 - 180 = 45 <= 45 -> 并入首段
            (226.0, False, [(0.0, 180.0), (180.0, 226.0)]),  # 226 - 180 = 46 > 45 -> 拆 2 段
            (359.0, False, [(0.0, 180.0), (180.0, 359.0)]),
            (360.0, False, [(0.0, 180.0), (180.0, 360.0)]),
            (361.0, False, [(0.0, 180.0), (180.0, 361.0)]),  # 361 - 360 = 1 <= 45 -> 并入第 2 段
            (405.0, False, [(0.0, 180.0), (180.0, 405.0)]),  # 405 - 360 = 45 <= 45 -> 并入第 2 段
            (406.0, False, [(0.0, 180.0), (180.0, 360.0), (360.0, 406.0)]),
            (720.0, False, [(0.0, 180.0), (180.0, 360.0), (360.0, 540.0), (540.0, 720.0)]),
        ]
        for dur, expect_direct, expect_windows in cases:
            self.assertEqual(dur <= 210.0, expect_direct, msg=f"direct check dur={dur}")
            wins = pvs.plan_ownership_windows(dur, seg_sec=180.0, tail_merge_sec=45.0)
            self.assertEqual(wins, expect_windows, msg=f"windows dur={dur}")
            # 检查归属区间严格连续无缝隙、零重叠
            self.assertEqual(wins[0][0], 0.0)
            self.assertEqual(wins[-1][1], dur)
            for j in range(1, len(wins)):
                self.assertEqual(wins[j][0], wins[j - 1][1])

    def test_02_real_lossless_segmentation_and_subtitle_roundtrip_1ms(self):
        """
        生成 430 秒（3 个 180s 分段）真实视频，执行完整预处理 + 无损切分 + 跨界模拟字幕转换还原，
        验证：实际切分起止、关键帧定位、Overlap、clip_offset_sec、数学时间轴还原误差 <= 1ms、零重复零漏句。
        """
        src = self.tmp / "long_430s_24fps.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=navy:s=160x90:r=24:d=430",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=430",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "48", "-bf", "0",
            "-c:a", "aac", "-b:a", "64k", str(src),
        ], check=True, capture_output=True)

        cmd = [
            sys.executable, str(SCRIPTS_DIR / "prepare_video_segments.py"),
            str(src), "--sampling-mode", "dynamic", "--encoder", "libx264", "--encode-workers", "2",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        mf = json.loads(res.stdout)
        temp_dir = Path(mf["temp_dir"])
        self.created_temp_dirs.append(temp_dir)

        segs = mf["segments"]
        self.assertEqual(len(segs), 3)
        self.assertEqual([(s["own_start_sec"], s["own_end_sec"]) for s in segs], [(0.0, 180.0), (180.0, 360.0), (360.0, 430.0)])

        # 校验每段无损切分真实起点、Overlap 与关键帧对齐
        for idx, seg in enumerate(segs):
            self.assertEqual(seg["mode"], "stream_copy")
            self.assertTrue(Path(seg["file_path"]).is_file())
            if idx == 0:
                self.assertEqual(seg["clip_offset_sec"], 0.0)
                self.assertGreaterEqual(seg["post_overlap_sec"], 4.8)
            else:
                # 关键帧在 2s 网格上，desired_start = own_start - 5s -> t_key <= own_start - 5s
                self.assertLessEqual(seg["clip_keyframe_sec"], seg["own_start_sec"] - 5.0 + 1e-3)
                self.assertGreaterEqual(seg["pre_overlap_sec"], 5.0)
                self.assertAlmostEqual(
                    seg["clip_offset_sec"],
                    seg["clip_keyframe_sec"] - seg["clip_v_start_sec"],
                    places=4,
                )
            if idx < len(segs) - 1:
                self.assertGreaterEqual(seg["post_overlap_sec"], 4.8)

        # 构造覆盖全片与所有分段边界（包含严格跨过 180.0s 与 360.0s 的字幕）的已知真值模拟字幕
        ground_truth = [
            (1.234, 4.567, "Alpha opening sentence at the very beginning."),
            (95.120, 99.845, "Bravo mid first segment sentence with precision."),
            (172.000, 175.400, "Charlie just before segment one pre overlap."),
            (176.500, 178.900, "Delta inside pre overlap before boundary one."),
            (179.100, 182.345, "Echo crossing the exact 180 second boundary smoothly."),
            (183.000, 186.250, "Foxtrot right after boundary one inside post overlap."),
            (270.400, 274.800, "Golf middle of second segment verification."),
            (356.200, 358.700, "Hotel before boundary two in overlap zone."),
            (359.250, 362.615, "India crossing the exact 360 second boundary cleanly."),
            (363.500, 367.125, "Juliet immediately after boundary two."),
            (422.000, 426.789, "Kilo final closing sentence near video end."),
        ]

        # 按每段真实区间 [clip_offset_sec, clip_offset_sec + clip_duration_sec] 映射为分段局部时间 JSON
        tr_dir = temp_dir / "transcripts"
        tr_dir.mkdir(parents=True, exist_ok=True)
        for seg in segs:
            off = float(seg["clip_offset_sec"])
            cdur = float(seg["clip_duration_sec"])
            seg_end = off + cdur
            local_items = []
            for gs, ge, txt in ground_truth:
                if gs >= off + 0.05 and ge <= seg_end - 0.05:
                    local_items.append({
                        "start": mts.sec_to_srt_time(gs - off),
                        "end": mts.sec_to_srt_time(ge - off),
                        "text": txt,
                    })
            (tr_dir / f"seg_{seg['seg_index']:03d}.json").write_text(
                json.dumps(local_items, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        out_srt = self.tmp / "merged_roundtrip.srt"
        cmd_m = [
            sys.executable, str(SCRIPTS_DIR / "merge_transcript_segments.py"),
            mf["manifest_path"], str(tr_dir), "-o", str(out_srt), "--overwrite",
        ]
        res_m = subprocess.run(cmd_m, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(res_m.returncode, 0, msg=res_m.stderr)

        restored = _parse_srt(out_srt.read_text(encoding="utf-8"))
        self.assertEqual(len(restored), len(ground_truth), msg=f"条数不符: {restored}")

        max_err_ms = 0.0
        for gt, got in zip(ground_truth, restored):
            self.assertEqual(got["text"], gt[2])
            s_err = abs(got["start"] - gt[0]) * 1000.0
            e_err = abs(got["end"] - gt[1]) * 1000.0
            max_err_ms = max(max_err_ms, s_err, e_err)
            self.assertLessEqual(s_err, 1.0, msg=f"起点还原误差超 1ms: gt={gt}, got={got}")
            self.assertLessEqual(e_err, 1.0, msg=f"终点还原误差超 1ms: gt={gt}, got={got}")

        # 确认无重复、单调递增
        for i in range(1, len(restored)):
            self.assertGreaterEqual(restored[i]["start"], restored[i - 1]["end"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
