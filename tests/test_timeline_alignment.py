#!/usr/bin/env python3
"""
test_timeline_alignment.py - align_timeline.py 多语种对齐、防 BGM 检测、CT2 稳定重试/看门狗、
主代理 reviewed_ids 复听闭环与两级缓存复用自动化回归测试
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
from unittest import mock
import wave

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import align_timeline as at  # noqa: E402


def write_synth_wav(path: Path, segments_db: list[tuple[float, float, float]], total_sec: float, sr: int = 16000):
    """合成指定时间段 RMS dBFS 的 16k 单声道 WAV（440Hz 正弦波 + 极低底噪）。"""
    n = int(round(total_sec * sr))
    buf = bytearray()
    for i in range(n):
        t = i / sr
        db = -62.0
        for s, e, seg_db in segments_db:
            if s <= t < e:
                db = max(db, seg_db)
        amp = min(0.95, 10.0 ** (db / 20.0)) * math.sqrt(2.0)
        val = int(max(-32767, min(32767, round(32767.0 * amp * math.sin(2.0 * math.pi * 440.0 * t)))))
        buf.extend(struct.pack("<h", val))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(buf))


class TestTimelineAlignment(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test_align_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_english_drift_and_fuzzy_tokens_preserve_text(self):
        """英文漂移 +1.8s~+2.5s + 数字/撇号/专名差异，校准后文字/序号/条数 100% 不变。"""
        wav = self.tmp / "en.wav"
        write_synth_wav(wav, [(1.0, 3.2, -16.0), (4.0, 6.4, -16.0), (7.5, 9.8, -16.0)], 11.0)
        orig_entries = [
            {"id": 1, "start": 3.0, "end": 5.2, "text": "We ran ten miles in the Vaporfly."},
            {"id": 2, "start": 6.2, "end": 8.4, "text": "Don't push too hard on easy days."},
            {"id": 3, "start": 9.3, "end": 10.9, "text": "Recovery matters more than pace."},
        ]
        srt_path = self.tmp / "en_raw.srt"
        srt_path.write_text(at.render_srt(orig_entries), encoding="utf-8")

        wh_json = self.tmp / "wh_en.json"
        wh_json.write_text(json.dumps({
            "language": "en",
            "segments": [
                {
                    "id": 1, "start": 1.0, "end": 9.8, "text": "",
                    "words": [
                        {"start": 1.00, "end": 1.25, "word": " We"},
                        {"start": 1.25, "end": 1.55, "word": " ran"},
                        {"start": 1.55, "end": 1.85, "word": " 10"},
                        {"start": 1.85, "end": 2.20, "word": " miles"},
                        {"start": 2.20, "end": 2.40, "word": " in"},
                        {"start": 2.40, "end": 2.60, "word": " the"},
                        {"start": 2.60, "end": 3.18, "word": " Vaporflys."},
                        {"start": 4.02, "end": 4.35, "word": " Dont"},
                        {"start": 4.35, "end": 4.70, "word": " push"},
                        {"start": 4.70, "end": 4.95, "word": " too"},
                        {"start": 4.95, "end": 5.30, "word": " hard"},
                        {"start": 5.30, "end": 5.50, "word": " on"},
                        {"start": 5.50, "end": 5.90, "word": " easy"},
                        {"start": 5.90, "end": 6.38, "word": " days."},
                        {"start": 7.52, "end": 8.05, "word": " Recovery"},
                        {"start": 8.05, "end": 8.50, "word": " matters"},
                        {"start": 8.50, "end": 8.85, "word": " more"},
                        {"start": 8.85, "end": 9.15, "word": " than"},
                        {"start": 9.15, "end": 9.78, "word": " pace."},
                    ],
                }
            ],
        }), encoding="utf-8")

        out_srt = self.tmp / "en_aligned.srt"
        out_json = self.tmp / "en_aligned.json"
        rep = at.align_srt(wav, srt_path, output_srt=out_srt, output_json=out_json, whisper_json=wh_json, wav_path=wav)
        self.assertEqual(rep["status"], "aligned")
        self.assertGreaterEqual(rep["token_match_rate"], 0.95)
        self.assertEqual(rep["shifted_ge_1_0s"], 3)

        aligned = at.parse_srt(out_srt)
        self.assertEqual(len(aligned), len(orig_entries))
        for o, a in zip(orig_entries, aligned):
            self.assertEqual(o["id"], a["id"])
            self.assertEqual(o["text"], a["text"])
        self.assertAlmostEqual(aligned[0]["start"], 1.0, delta=0.15)
        self.assertAlmostEqual(aligned[0]["end"], 3.18, delta=0.15)
        self.assertAlmostEqual(aligned[1]["start"], 4.02, delta=0.15)
        self.assertAlmostEqual(aligned[2]["start"], 7.52, delta=0.15)

    def test_japanese_and_korean_char_level_and_multichar_token_split(self):
        """日韩无空格 + 多字 Whisper token 线性细分 + 假名等价 + 夹杂英文词。"""
        wav = self.tmp / "ja_ko.wav"
        write_synth_wav(wav, [(0.5, 2.8, -16.0), (3.2, 5.4, -16.0)], 6.5)
        orig_entries = [
            {"id": 1, "start": 1.6, "end": 3.8, "text": "マラソンでSub3を目指す練習"},
            {"id": 2, "start": 4.2, "end": 6.0, "text": "오늘은 회복 러닝을 합니다"},
        ]
        srt_path = self.tmp / "jako.srt"
        srt_path.write_text(at.render_srt(orig_entries), encoding="utf-8")
        wh_json = self.tmp / "wh_jako.json"
        wh_json.write_text(json.dumps({
            "language": "ja",
            "segments": [{
                "id": 1, "start": 0.5, "end": 5.4, "text": "",
                "words": [
                    {"start": 0.50, "end": 1.10, "word": "まらそんで"},
                    {"start": 1.10, "end": 1.60, "word": "Sub3"},
                    {"start": 1.60, "end": 2.20, "word": "を目指"},
                    {"start": 2.20, "end": 2.80, "word": "す練習"},
                    {"start": 3.20, "end": 3.80, "word": "오늘은"},
                    {"start": 3.80, "end": 4.30, "word": "회복"},
                    {"start": 4.30, "end": 4.85, "word": "러닝을"},
                    {"start": 4.85, "end": 5.38, "word": "합니다"},
                ],
            }],
        }, ensure_ascii=False), encoding="utf-8")

        out_srt = self.tmp / "jako_aligned.srt"
        rep = at.align_srt(wav, srt_path, output_srt=out_srt, whisper_json=wh_json, wav_path=wav)
        self.assertEqual(rep["status"], "aligned")
        self.assertGreaterEqual(rep["token_match_rate"], 0.95)
        aligned = at.parse_srt(out_srt)
        self.assertEqual([e["text"] for e in aligned], [e["text"] for e in orig_entries])
        self.assertAlmostEqual(aligned[0]["start"], 0.5, delta=0.15)
        self.assertAlmostEqual(aligned[0]["end"], 2.8, delta=0.15)
        self.assertAlmostEqual(aligned[1]["start"], 3.2, delta=0.15)
        self.assertAlmostEqual(aligned[1]["end"], 5.38, delta=0.15)

    def test_acoustic_polish_protects_soft_tail_and_resolves_overlap(self):
        """声学收边裁前导/尾部纯静音，但完整保留 -35 dB 轻声尾音，并在能量谷底消解重叠。"""
        wav = self.tmp / "soft_tail.wav"
        write_synth_wav(
            wav,
            [(0.6, 1.8, -16.0), (1.8, 2.15, -35.0), (2.9, 4.0, -16.0)],
            4.6,
        )
        rows = [
            {"id": 1, "text": "first sentence", "orig_start": 0.0, "orig_end": 2.9,
             "start": 0.0, "end": 2.85, "matched_tokens": 2, "total_tokens": 2, "match_ratio": 1.0, "status": "aligned"},
            {"id": 2, "text": "second sentence", "orig_start": 2.7, "orig_end": 4.2,
             "start": 2.65, "end": 4.5, "matched_tokens": 2, "total_tokens": 2, "match_ratio": 1.0, "status": "aligned"},
        ]
        trimmed, _ = at.apply_acoustic_polish(rows, wav, 4.6)
        self.assertGreaterEqual(trimmed, 1)
        self.assertGreaterEqual(rows[0]["start"], 0.48)
        self.assertLessEqual(rows[0]["start"], 0.60)
        self.assertGreaterEqual(rows[0]["end"], 2.15)
        self.assertLessEqual(rows[0]["end"], 2.40)
        self.assertLessEqual(rows[0]["end"], rows[1]["start"])
        self.assertGreaterEqual(rows[1]["start"], 2.78)
        self.assertLessEqual(rows[1]["end"], 4.20)

    def test_unmatched_interpolation_and_repeat_phrase_guard(self):
        """未匹配句平滑插值且入 review_candidates；重复口头禅不跨几十秒误锚定。"""
        wav = self.tmp / "rep.wav"
        write_synth_wav(wav, [(1.0, 3.0, -16.0), (4.0, 5.0, -16.0), (6.0, 8.0, -16.0), (65.0, 67.0, -16.0)], 70.0)
        orig_entries = [
            {"id": 1, "start": 1.5, "end": 3.5, "text": "yeah right let us begin the warm up"},
            {"id": 2, "start": 4.5, "end": 5.5, "text": "hahahaha"},
            {"id": 3, "start": 6.5, "end": 8.5, "text": "now check your cadence on the watch"},
            {"id": 4, "start": 65.5, "end": 67.5, "text": "yeah right that wraps up today"},
        ]
        srt_path = self.tmp / "rep.srt"
        srt_path.write_text(at.render_srt(orig_entries), encoding="utf-8")
        wh_json = self.tmp / "wh_rep.json"
        wh_json.write_text(json.dumps({
            "language": "en",
            "segments": [{
                "id": 1, "start": 1.0, "end": 67.0, "text": "",
                "words": [
                    {"start": 1.0, "end": 1.3, "word": " yeah"},
                    {"start": 1.3, "end": 1.6, "word": " right"},
                    {"start": 1.6, "end": 1.8, "word": " let"},
                    {"start": 1.8, "end": 2.0, "word": " us"},
                    {"start": 2.0, "end": 2.3, "word": " begin"},
                    {"start": 2.3, "end": 2.5, "word": " the"},
                    {"start": 2.5, "end": 2.75, "word": " warm"},
                    {"start": 2.75, "end": 3.0, "word": " up"},
                    {"start": 6.0, "end": 6.3, "word": " now"},
                    {"start": 6.3, "end": 6.6, "word": " check"},
                    {"start": 6.6, "end": 6.8, "word": " your"},
                    {"start": 6.8, "end": 7.2, "word": " cadence"},
                    {"start": 7.2, "end": 7.4, "word": " on"},
                    {"start": 7.4, "end": 7.6, "word": " the"},
                    {"start": 7.6, "end": 8.0, "word": " watch"},
                    {"start": 65.0, "end": 65.3, "word": " yeah"},
                    {"start": 65.3, "end": 65.6, "word": " right"},
                    {"start": 65.6, "end": 65.9, "word": " that"},
                    {"start": 65.9, "end": 66.3, "word": " wraps"},
                    {"start": 66.3, "end": 66.6, "word": " up"},
                    {"start": 66.6, "end": 67.0, "word": " today"},
                ],
            }],
        }), encoding="utf-8")

        out_srt = self.tmp / "rep_aligned.srt"
        rep = at.align_srt(wav, srt_path, output_srt=out_srt, whisper_json=wh_json, wav_path=wav)
        self.assertEqual(rep["unmatched_cues"], 1)
        self.assertIn(2, rep["review_candidate_ids"])
        aligned = at.parse_srt(out_srt)
        self.assertGreaterEqual(aligned[1]["start"], aligned[0]["end"])
        self.assertLessEqual(aligned[1]["end"], aligned[2]["start"])
        self.assertAlmostEqual(aligned[3]["start"], 65.0, delta=0.2)

    def test_bgm_anomaly_conditions_at_100pct_match_and_no_30_cap(self):
        """即使 100% 匹配率也检出全部 6 类防 BGM 异常，且取消前 30 条截断限制。"""
        rows = []
        t = 1.0
        # 1) 提前出现 >= 0.5s
        rows.append({
            "id": 1, "text": "early cue", "orig_start": t + 0.6, "orig_end": t + 2.6,
            "start": t, "end": t + 2.5, "matched_tokens": 2, "total_tokens": 2, "match_ratio": 1.0,
            "max_en_word_dur": 0.4, "max_cjk_char_dur": 0.0, "max_internal_gap": 0.1, "is_cjk_cue": False, "status": "aligned",
        })
        t += 4.0
        # 2) 延迟消失 >= 0.5s
        rows.append({
            "id": 2, "text": "late end cue", "orig_start": t, "orig_end": t + 2.0,
            "start": t, "end": t + 2.6, "matched_tokens": 3, "total_tokens": 3, "match_ratio": 1.0,
            "max_en_word_dur": 0.4, "max_cjk_char_dur": 0.0, "max_internal_gap": 0.1, "is_cjk_cue": False, "status": "aligned",
        })
        t += 4.0
        # 3) 英文单词 >= 1.6s
        rows.append({
            "id": 3, "text": "long word", "orig_start": t, "orig_end": t + 2.2,
            "start": t, "end": t + 2.2, "matched_tokens": 2, "total_tokens": 2, "match_ratio": 1.0,
            "max_en_word_dur": 1.75, "max_cjk_char_dur": 0.0, "max_internal_gap": 0.1, "is_cjk_cue": False, "status": "aligned",
        })
        t += 4.0
        # 4) 日/韩单字符 >= 0.9s
        rows.append({
            "id": 4, "text": "走る練習", "orig_start": t, "orig_end": t + 2.0,
            "start": t, "end": t + 2.0, "matched_tokens": 4, "total_tokens": 4, "match_ratio": 1.0,
            "max_en_word_dur": 0.0, "max_cjk_char_dur": 0.95, "max_internal_gap": 0.1, "is_cjk_cue": True, "status": "aligned",
        })
        t += 4.0
        # 5) 句内词间隔 >= 1.5s
        rows.append({
            "id": 5, "text": "gap inside", "orig_start": t, "orig_end": t + 2.5,
            "start": t, "end": t + 2.5, "matched_tokens": 2, "total_tokens": 2, "match_ratio": 1.0,
            "max_en_word_dur": 0.3, "max_cjk_char_dur": 0.0, "max_internal_gap": 1.65, "is_cjk_cue": False, "status": "aligned",
        })
        t += 4.0
        # 6) 短句异常拉长 + 7) 整条 >= 8.0s
        rows.append({
            "id": 6, "text": "short line", "orig_start": t, "orig_end": t + 1.2,
            "start": t - 0.1, "end": t + 2.9, "matched_tokens": 2, "total_tokens": 2, "match_ratio": 1.0,
            "max_en_word_dur": 0.4, "max_cjk_char_dur": 0.0, "max_internal_gap": 0.1, "is_cjk_cue": False, "status": "aligned",
        })
        t += 5.0
        rows.append({
            "id": 7, "text": "very long continuous subtitle line", "orig_start": t, "orig_end": t + 8.1,
            "start": t, "end": t + 8.2, "matched_tokens": 5, "total_tokens": 5, "match_ratio": 1.0,
            "max_en_word_dur": 0.4, "max_cjk_char_dur": 0.0, "max_internal_gap": 0.1, "is_cjk_cue": False, "status": "aligned",
        })
        # 追加 28 条任一端偏移 >= 1.0s 的 100% 匹配字幕，使总异常达到 35 条（超过原 30 条上限）
        for cid in range(8, 36):
            t += 10.0
            rows.append({
                "id": cid, "text": f"shifted line {cid}", "orig_start": t, "orig_end": t + 2.0,
                "start": t + 1.1, "end": t + 3.1, "matched_tokens": 3, "total_tokens": 3, "match_ratio": 1.0,
                "max_en_word_dur": 0.3, "max_cjk_char_dur": 0.0, "max_internal_gap": 0.1, "is_cjk_cue": False, "status": "aligned",
            })

        rep = at.summarize_and_flag(
            rows, status="aligned", engine_info={"engine": "test"}, trimmed_cues=0, overlap_resolved=0
        )
        self.assertEqual(rep["token_match_rate"], 1.0)
        self.assertEqual(rep["review_candidates_total"], 35)
        self.assertEqual(len(rep["review_candidates"]), 35)  # 完整返回，不截断 30 条
        self.assertEqual(rep["review_candidate_ids"], list(range(1, 36)))
        by_id = {c["id"]: c["reason"] for c in rep["review_candidates"]}
        self.assertIn("提前出现", by_id[1])
        self.assertIn("延迟消失", by_id[2])
        self.assertIn("英文单词持续≥1.6s", by_id[3])
        self.assertIn("日韩单字持续≥0.9s", by_id[4])
        self.assertIn("句内词间隔≥1.5s", by_id[5])
        self.assertIn("短句异常拉长", by_id[6])
        self.assertIn("整条字幕持续≥8s", by_id[7])
        self.assertIn("任一端偏移≥1s", by_id[35])

    def test_reviewed_ids_patch_keep_original_keep_aligned_and_verify(self):
        """复听兜底：支持微调、keep_original 优先保留原轴、keep_aligned 确认，--verify-reviewed 拦截漏听与哈希变更。"""
        wav = self.tmp / "rev.wav"
        write_synth_wav(wav, [(1.0, 2.5, -16.0), (4.0, 5.5, -16.0), (7.0, 8.5, -16.0)], 10.0)
        orig_entries = [
            {"id": 1, "start": 2.2, "end": 3.7, "text": "alpha beta"},
            {"id": 2, "start": 5.2, "end": 6.7, "text": "gamma delta"},
            {"id": 3, "start": 8.2, "end": 9.7, "text": "epsilon zeta"},
        ]
        srt_path = self.tmp / "rev.srt"
        srt_path.write_text(at.render_srt(orig_entries), encoding="utf-8")
        wh_json = self.tmp / "wh_rev.json"
        wh_json.write_text(json.dumps({
            "language": "en",
            "segments": [{
                "id": 1, "start": 1.0, "end": 8.5, "text": "",
                "words": [
                    {"start": 1.0, "end": 1.7, "word": " alpha"},
                    {"start": 1.7, "end": 2.5, "word": " beta"},
                    {"start": 4.0, "end": 4.7, "word": " gamma"},
                    {"start": 4.7, "end": 5.5, "word": " delta"},
                    {"start": 7.0, "end": 7.7, "word": " epsilon"},
                    {"start": 7.7, "end": 8.5, "word": " zeta"},
                ],
            }],
        }), encoding="utf-8")

        out_srt = self.tmp / "rev_aligned.srt"
        out_json = self.tmp / "rev_aligned.json"
        rep = at.align_srt(wav, srt_path, output_srt=out_srt, output_json=out_json, whisper_json=wh_json, wav_path=wav)
        self.assertEqual(rep["pending_review_ids"], [1, 2, 3])

        # 未复听前应拦截
        ok, vres = at.verify_reviewed(out_json, expected_input_srt=srt_path)
        self.assertFalse(ok)
        self.assertEqual(vres["status"], "review_incomplete")
        self.assertEqual(vres["pending_review_ids"], [1, 2, 3])

        # #1 微调、#2 优先保留原轴、#3 复听确认候选轴无误
        patch_file = self.tmp / "patch.json"
        patch_file.write_text(json.dumps([
            {"id": 1, "start": 1.05, "end": 2.45, "reason": "人声开口1.05"},
            {"id": 2, "keep_original": True, "reason": "伴奏干扰，保留原轴"},
        ], ensure_ascii=False), encoding="utf-8")
        pres = at.apply_manual_patch(
            patch_file, mark_reviewed_ids=[3], target_json=out_json, target_srt=out_srt
        )
        self.assertEqual(pres["reviewed_ids"], [1, 2, 3])
        self.assertEqual(pres["pending_review_ids"], [])
        self.assertEqual(pres["report"]["manual_patched_cues"], 1)
        self.assertEqual(pres["report"]["reverted_to_original_cues"], 1)
        self.assertEqual(pres["report"]["kept_aligned_reviewed_cues"], 1)

        patched_srt = at.parse_srt(out_srt)
        self.assertAlmostEqual(patched_srt[0]["start"], 1.05, places=3)
        self.assertAlmostEqual(patched_srt[1]["start"], 5.2, places=3)  # 已回退主代理原轴
        self.assertAlmostEqual(patched_srt[1]["end"], 6.7, places=3)

        # 复听齐全且 source_hash 一致 -> 校验通过
        ok2, vres2 = at.verify_reviewed(out_json, expected_input_srt=srt_path)
        self.assertTrue(ok2)
        self.assertEqual(vres2["status"], "verified")

        # 修改原语 SRT 后校验 source_hash 不匹配 -> 拦截
        srt_path.write_text(
            at.render_srt([{**orig_entries[0], "text": "alpha beta modified"}, orig_entries[1], orig_entries[2]]),
            encoding="utf-8",
        )
        ok3, vres3 = at.verify_reviewed(out_json, expected_input_srt=srt_path)
        self.assertFalse(ok3)
        self.assertEqual(vres3["status"], "source_hash_mismatch")

    def test_whisper_env_isolation_retries_and_stall_watchdog(self):
        """验证 CT2 环境变量仅传给子进程，60s 临时重试、OOM 降 512MB 保持原精度、120s 无进展终止。"""
        # 1) 环境变量隔离
        self.assertNotIn("CT2_CUDA_ALLOCATOR", os.environ)
        env = at._build_whisper_env(at.CT2_ALLOCATOR_CONFIG_DEFAULT)
        self.assertEqual(env["CT2_CUDA_ALLOCATOR"], "cub_caching")
        self.assertEqual(env["CT2_CUDA_CACHING_ALLOCATOR_CONFIG"], "2,6,27,1073741824")
        self.assertNotIn("CT2_CUDA_ALLOCATOR", os.environ)

        # 准备假 exe 与假 model.bin
        fake_exe = self.tmp / "faster-whisper-xxl.exe"
        fake_exe.write_bytes(b"fake")
        model_dir = self.tmp / "_models"
        (model_dir / "faster-whisper-large-v2").mkdir(parents=True)
        (model_dir / "faster-whisper-large-v2" / "model.bin").write_bytes(b"weights")
        wav = self.tmp / "a.wav"
        write_synth_wav(wav, [(0.2, 1.0, -16.0)], 1.5)
        out_dir = self.tmp / "wout"

        sample_json = {"language": "en", "segments": [{"id": 1, "start": 0.2, "end": 1.0, "words": [{"start": 0.2, "end": 1.0, "word": "hi"}]}]}

        # 2) 启动 60s 内临时故障 -> 自动重试 1 次成功
        seen_envs = []
        calls = {"n": 0}

        def fake_once_temp(cmd, cwd, child_env, watch_file, stall_timeout_sec=120.0):
            calls["n"] += 1
            seen_envs.append((child_env["CT2_CUDA_CACHING_ALLOCATOR_CONFIG"], cmd))
            if calls["n"] == 1:
                return 1, 3.2, False, "transient driver glitch"
            watch_file.write_text(json.dumps(sample_json), encoding="utf-8")
            return 0, 2.0, False, "ok"

        with mock.patch.object(at, "_run_whisper_once", side_effect=fake_once_temp):
            data, dev, ctype, alloc, notes = at.run_faster_whisper(
                wav, out_dir, whisper_exe=fake_exe, model="large-v2", model_dir=model_dir,
                language="en", device="cuda", compute_type="auto",
            )
        self.assertEqual(calls["n"], 2)
        self.assertEqual(alloc, "2,6,27,1073741824")
        self.assertEqual(ctype, "auto")
        self.assertTrue(any("临时故障" in n for n in notes))

        # 3) 显存不足 OOM -> 末项降至 536870912 重试且保持原有 compute_type=auto
        seen_oom = []
        calls_oom = {"n": 0}

        def fake_once_oom(cmd, cwd, child_env, watch_file, stall_timeout_sec=120.0):
            calls_oom["n"] += 1
            seen_oom.append((child_env["CT2_CUDA_CACHING_ALLOCATOR_CONFIG"], cmd))
            if calls_oom["n"] == 1:
                return 1, 5.0, False, "CUDA failed with error out of memory"
            watch_file.write_text(json.dumps(sample_json), encoding="utf-8")
            return 0, 4.0, False, "ok"

        with mock.patch.object(at, "_run_whisper_once", side_effect=fake_once_oom):
            _, _, ctype2, alloc2, notes2 = at.run_faster_whisper(
                wav, out_dir, whisper_exe=fake_exe, model="large-v2", model_dir=model_dir,
                language="en", device="cuda", compute_type="auto",
            )
        self.assertEqual(calls_oom["n"], 2)
        self.assertEqual(seen_oom[0][0], "2,6,27,1073741824")
        self.assertEqual(seen_oom[1][0], "2,6,27,536870912")
        self.assertEqual(alloc2, "2,6,27,536870912")
        self.assertEqual(ctype2, "auto")  # 保持原有识别精度
        self.assertTrue(any("536870912" in n for n in notes2))

        # 4) 连续 120 秒无进展 -> 立刻终止并报错（由上层降级保留原轴）
        with mock.patch.object(at, "_run_whisper_once", return_value=(-1, 120.1, True, "")):
            with self.assertRaises(RuntimeError) as ctx:
                at.run_faster_whisper(
                    wav, out_dir, whisper_exe=fake_exe, model="large-v2", model_dir=model_dir,
                    language="en", device="cuda", compute_type="auto",
                )
            self.assertIn("无进展", str(ctx.exception))

    def test_two_level_cache_reuse_and_invalidation(self):
        """验证：同输入直复完整结果不覆盖修补轴；仅改纠错稿复用 WAV+Whisper JSON；改语种/模型自动失效。"""
        wav = self.tmp / "media.wav"
        write_synth_wav(wav, [(0.5, 2.0, -16.0), (2.5, 4.0, -16.0)], 5.0)
        work = self.tmp / "job_temp"
        work.mkdir()

        fake_exe = self.tmp / "faster-whisper-xxl.exe"
        fake_exe.write_bytes(b"fake")
        model_dir = self.tmp / "_models"
        (model_dir / "faster-whisper-large-v2").mkdir(parents=True)
        (model_dir / "faster-whisper-large-v2" / "model.bin").write_bytes(b"weights")

        srt = self.tmp / "src.srt"
        srt.write_text(at.render_srt([
            {"id": 1, "start": 0.6, "end": 2.1, "text": "hello world"},
            {"id": 2, "start": 2.6, "end": 4.1, "text": "keep running"},
        ]), encoding="utf-8")
        out_srt = self.tmp / "out_aligned.srt"
        out_json = work / "aligned_timeline.json"

        wh_payload = {
            "language": "en",
            "segments": [{
                "id": 1, "start": 0.5, "end": 4.0, "text": "",
                "words": [
                    {"start": 0.5, "end": 1.2, "word": " hello"},
                    {"start": 1.2, "end": 2.0, "word": " world"},
                    {"start": 2.5, "end": 3.2, "word": " keep"},
                    {"start": 3.2, "end": 4.0, "word": " running"},
                ],
            }],
        }
        whisper_calls = {"n": 0}

        def fake_whisper(wav_p, out_d, **kwargs):
            whisper_calls["n"] += 1
            out_d.mkdir(parents=True, exist_ok=True)
            (out_d / f"{wav_p.stem}.json").write_text(json.dumps(wh_payload), encoding="utf-8")
            return wh_payload, "cuda", "auto", at.CT2_ALLOCATOR_CONFIG_DEFAULT, []

        with mock.patch.object(at, "run_faster_whisper", side_effect=fake_whisper):
            # 第 1 次运行：完整抽取与推理
            r1 = at.align_srt(
                wav, srt, output_srt=out_srt, output_json=out_json, temp_dir=work,
                language="en", whisper_exe=fake_exe, model="large-v2", model_dir=model_dir,
            )
            self.assertEqual(whisper_calls["n"], 1)
            self.assertEqual(r1["cache_level"], "none")
            self.assertFalse(r1["reused"])

            # 主代理手工修补第 1 条
            pf = self.tmp / "p.json"
            pf.write_text(json.dumps([{"id": 1, "start": 0.55, "end": 1.95, "reason": "复听"}]), encoding="utf-8")
            at.apply_manual_patch(pf, target_json=out_json, target_srt=out_srt)

            # 第 2 次相同输入：直接复用完整结果，不重跑 Whisper，不覆盖已修正时间轴和 reviewed_ids
            r2 = at.align_srt(
                wav, srt, output_srt=out_srt, output_json=out_json, temp_dir=work,
                language="en", whisper_exe=fake_exe, model="large-v2", model_dir=model_dir,
                overwrite=True,
            )
            self.assertEqual(whisper_calls["n"], 1)
            self.assertTrue(r2["reused"])
            self.assertEqual(r2["cache_level"], "full_result")
            self.assertEqual(r2["reviewed_ids"], [1])
            self.assertAlmostEqual(at.parse_srt(out_srt)[0]["start"], 0.55, places=3)

            # 第 3 次仅修改纠错稿（source_hash 变）：复用 WAV + Whisper JSON 秒级重映射，仍不重跑 GPU！
            srt.write_text(at.render_srt([
                {"id": 1, "start": 0.6, "end": 2.1, "text": "hello world!"},
                {"id": 2, "start": 2.6, "end": 4.1, "text": "keep running fast"},
            ]), encoding="utf-8")
            r3 = at.align_srt(
                wav, srt, output_srt=out_srt, output_json=out_json, temp_dir=work,
                language="en", whisper_exe=fake_exe, model="large-v2", model_dir=model_dir,
                overwrite=True,
            )
            self.assertEqual(whisper_calls["n"], 1)
            self.assertFalse(r3["reused"])
            self.assertEqual(r3["cache_level"], "wav_and_whisper_json")

            # 第 4 次改变语种 en -> ja：Whisper 缓存自动失效，触发重新推理（但复用同原片 WAV）
            r4 = at.align_srt(
                wav, srt, output_srt=out_srt, output_json=out_json, temp_dir=work,
                language="ja", whisper_exe=fake_exe, model="large-v2", model_dir=model_dir,
                overwrite=True,
            )
            self.assertEqual(whisper_calls["n"], 2)
            self.assertEqual(r4["cache_level"], "wav_only")

    def test_fallback_when_exe_missing_and_overlap_patch_blocked(self):
        """exe 缺失时不崩溃，告警并原样保留时间轴；非法重叠 patch 报错拦截。"""
        wav = self.tmp / "fb.wav"
        write_synth_wav(wav, [(0.5, 2.0, -16.0), (2.5, 4.0, -16.0)], 5.0)
        orig_entries = [
            {"id": 1, "start": 0.5, "end": 2.0, "text": "Hello world."},
            {"id": 2, "start": 2.5, "end": 4.0, "text": "Second line."},
        ]
        srt_path = self.tmp / "fb.srt"
        srt_path.write_text(at.render_srt(orig_entries), encoding="utf-8")
        out_srt = self.tmp / "fb_aligned.srt"
        out_json = self.tmp / "fb_aligned.json"

        rep = at.align_srt(
            wav, srt_path,
            output_srt=out_srt, output_json=out_json,
            whisper_exe=self.tmp / "not_exist_whisper.exe",
            wav_path=wav,
        )
        self.assertEqual(rep["status"], "fallback_kept_original")
        self.assertTrue(rep["fallback"])
        self.assertIn("warning", rep)
        self.assertEqual(at.parse_srt(out_srt), orig_entries)

        patch_bad = self.tmp / "patch_bad.json"
        patch_bad.write_text(json.dumps([{"id": 1, "start": 0.45, "end": 3.00}]), encoding="utf-8")
        with self.assertRaises(ValueError):
            at.apply_manual_patch(patch_bad, target_json=out_json, target_srt=out_srt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
