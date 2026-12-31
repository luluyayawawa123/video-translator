"""两个文件的同一次发声、同文件重复、分段冲突和审核记录。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from merge_transcript_segments import merge_all_segments


class OverlapReview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def prepare(self, left, right, cut=180):
        self.manifest = {"video": {"path": str(self.folder / "test.mp4"), "duration_sec": cut + 90},
                         "segments": []}
        for i, (rows, offset, length, start, end) in enumerate((
                (left, 0, cut + 5, 0, cut), (right, cut - 6, 96, cut, cut + 90))):
            self.manifest["segments"].append(dict(seg_index=i, clip_offset_sec=offset, clip_duration_sec=length,
                                                  own_start_sec=start, own_end_sec=end))
            items = [dict(start=a - offset, end=b - offset, text=text, speaker=who[0] if who else None)
                     for a, b, text, *who in rows]
            (self.folder / f"seg_{i:03d}.json").write_text(json.dumps(items), encoding="utf-8")
        (self.folder / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def run_cli(self, *args):
        res = subprocess.run([sys.executable, str(SCRIPTS / "merge_transcript_segments.py"),
                              str(self.folder / "manifest.json"), str(self.folder), *args],
                             capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertTrue(res.stdout, res.stderr)
        return res.returncode, json.loads(res.stdout)

    def test_repeated_words_inside_file_survive(self):
        rows = [(182, 183, "Number five."), (183.2, 185, "Number five is from Lucas."),
                (239, 240, "Again!"), (240, 241, "Again!")]
        self.prepare([(179, 181, "Crossing.")], [(179, 181, "Crossing."), *rows])
        out, reports = merge_all_segments(self.manifest, self.folder)
        self.assertEqual([v["text"] for v in out], ["Crossing."] + [x[2] for x in rows])
        self.assertEqual(reports[0]["skipped_overlap_items"], 1)
        self.assertFalse(reports[0]["conflicts"])

    def test_true_repetition_on_either_side(self):
        self.prepare([(179, 180, "Turn right.")], [(180.1, 181, "Turn right.")])
        out, reports = merge_all_segments(self.manifest, self.folder)
        self.assertEqual([v["start"] for v in out], [179, 180.1])
        self.assertEqual(reports[0]["deduplicated"], [])

    def test_one_match_per_utterance_and_owner_at_all_steps(self):
        for cut in (180, 360, 540):
            with self.subTest(cut=cut):
                self.prepare([(cut-1, cut, "Go!"), (cut+0.1, cut+1, "Go!")],
                             [(cut-0.98, cut, "go."), (cut+0.1, cut+1, "Go!")], cut)
                out, reports = merge_all_segments(self.manifest, self.folder)
                self.assertEqual([x["seg_index"] for x in out], [0, 1])
                audit = reports[0]["deduplicated"]
                self.assertEqual(len(audit), 2)
                self.assertEqual(audit[0]["removed"]["text"], "go.")
                self.assertEqual(audit[1]["kept"]["start"], cut+0.1)
                self.assertEqual(reports[0]["overlap_sec"], [cut-6, cut+5])

    def test_missing_peer_never_discards_speech(self):
        self.prepare([(181, 182, "Only left.")], [(177, 178, "Only right.")])
        out, reports = merge_all_segments(self.manifest, self.folder)
        self.assertEqual([x["text"] for x in out], ["Only right.", "Only left."])
        self.assertEqual(len(reports[0]["unpaired"]), 2)

    def test_different_or_partial_words_do_not_overwrite_any_srt(self):
        srt = self.folder / "test_raw.srt"
        srt.write_text("original", encoding="utf-8")
        for a, b in (("I wrote", "I said"), ("if these", "if any of these"),
                     ("Number five.", "Number five is from Lucas."), ("1.5", "15"),
                     ("-5%", "5%"), ("10%", "10"), ("a part", "apart")):
            self.prepare([(179, 181, a)], [(179, 181, b)])
            code, report = self.run_cli("--overwrite")
            self.assertEqual((code, report["status"]), (2, "review_required"))
            self.assertEqual(report["boundaries"][0]["conflicts"][0]["left"]["text"], a)
            self.assertEqual(srt.read_text(encoding="utf-8"), "original")

    def test_different_speakers_require_review(self):
        self.prepare([(179, 181, "Go!", "00")], [(179, 181, "Go!", "01")])
        code, report = self.run_cli("--multi-speaker")
        self.assertEqual(code, 2)
        self.assertEqual(report["boundaries"][0]["deduplicated"], [])
        self.assertFalse((self.folder / "speaker_map.json").exists())

    def test_time_mismatch_and_ambiguous_pair_are_flagged(self):
        for rows in ([(180.8, 181.9, "Yes")], [(179, 180.9, "Yes"), (179.1, 181, "Yes")]):
            self.prepare([(179, 181, "Yes")], rows)
            code, report = self.run_cli()
            self.assertEqual(code, 2)
            self.assertEqual(report["boundaries"][0]["deduplicated"], [])

    def test_cut_word_and_expanded_phrase_need_audio_before_write(self):
        for a, b in (("you have much more", "much more"),
                     ("Number five.", "Number five. Number five is from Lucas.")):
            self.prepare([(180.03, 180.71, a)], [(180.03, 183.07, b)])
            code, report = self.run_cli()
            self.assertEqual(code, 2)
            self.assertFalse((self.folder / "test_raw.srt").exists())
            self.assertEqual(report["boundaries"][0]["conflicts"][0]["right"]["text"], b)

    def test_seven_tenths_threshold_and_audit(self):
        self.prepare([(179, 180, "Hi!")], [(179.3, 180.3, "Hi.")])
        code, report = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(report["boundaries"][0]["deduplicated"][0]["shared_fraction"], 0.7)
        self.prepare([(179, 180, "Hi!")], [(179.301, 180.301, "Hi.")])
        self.assertEqual(self.run_cli()[0], 2)

    def test_audited_cli_and_speaker_map(self):
        row = (179, 181, "Go!", "00")
        self.prepare([row], [row, (181.5, 182, "Go!", "01")])
        code, report = self.run_cli("--multi-speaker")
        self.assertEqual((code, report["total_entries"]), (0, 2))
        self.assertEqual(report["boundaries"][0]["deduplicated"][0]["removed"]["start"], 179.0)
        self.assertEqual(json.loads(Path(report["speaker_map"]).read_text(encoding="utf-8")),
                         {"1": "SPEAKER_00", "2": "SPEAKER_01"})


if __name__ == "__main__":
    unittest.main()
