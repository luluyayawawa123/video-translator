#!/usr/bin/env python3
"""
merge_transcript_segments.py - 将多模态分段转录 JSON 合并为全局绝对时间轴的原语 SRT

工作原理：
1. 读取 prepare_video_segments.py 生成的 manifest.json。
2. 读取每段对应的局部转录 JSON（seg_000.json, seg_001.json...），按每段精确的 clip_offset_sec
   换算为原视频全局绝对时间轴。
3. 只在相邻文件的共同时间内匹配词序、说话人和时间均一致的发声，逐项记录去重依据。
4. 冲突先回听，未解决前不写文件。保留只出现一次的语句与真实重复。
5. 输出交界前后各 2 条及去重明细，安全落盘到源视频同目录。

仅依赖 Python 标准库。
"""

import argparse
from bisect import bisect_left
from collections import Counter
import json
import re
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def parse_time_to_sec(val) -> float:
    """支持浮点秒数、HH:MM:SS,mmm、HH:MM:SS.mmm、MM:SS,mmm、MM:SS.mmm。"""
    if isinstance(val, (int, float)):
        return float(val)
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
    # 纯数字字符串
    try:
        return float(str(val).strip())
    except ValueError as exc:
        raise ValueError(f"无法解析时间戳: {val!r}") from exc


def sec_to_srt_time(sec: float) -> str:
    ms_total = max(0, int(round(sec * 1000)))
    h = ms_total // 3600000
    m = (ms_total % 3600000) // 60000
    s = (ms_total % 60000) // 1000
    ms = ms_total % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


SPEAKER_ID_RE = re.compile(r"^SPEAKER_(\d+)$", re.IGNORECASE)
SPEAKER_PREFIX_RE = re.compile(r"^\[SPEAKER_(\d+)\]\s*", re.IGNORECASE)


def normalize_speaker_tag(raw_speaker: str | None, text: str) -> tuple[str | None, str]:
    """提取并规范化说话人标签为 SPEAKER_XX（至少两位数字），同时保证正文干净无前缀。"""
    speaker_val = raw_speaker.strip() if isinstance(raw_speaker, str) and raw_speaker.strip() else None
    clean_text = text
    m_prefix = SPEAKER_PREFIX_RE.match(clean_text)
    if m_prefix:
        num = int(m_prefix.group(1))
        if not speaker_val:
            speaker_val = f"SPEAKER_{num:02d}"
        clean_text = SPEAKER_PREFIX_RE.sub("", clean_text, count=1).strip()

    if not speaker_val:
        return None, clean_text

    # 兼容直接写 "0" / "00" / "[SPEAKER_00]" / "SPEAKER_0" 等，统一规范为 SPEAKER_00
    s_clean = speaker_val.strip("[]() ").upper()
    m_id = SPEAKER_ID_RE.fullmatch(s_clean)
    if m_id:
        return f"SPEAKER_{int(m_id.group(1)):02d}", clean_text
    if re.fullmatch(r"\d+", s_clean):
        return f"SPEAKER_{int(s_clean):02d}", clean_text
    raise ValueError(f"非法说话人标签格式: {raw_speaker!r}（应为 SPEAKER_00、SPEAKER_01 等）")


def load_segment_items(json_path: Path, seg_meta: dict, multi_speaker: bool = False) -> list[dict]:
    raw = json.loads(json_path.read_text(encoding="utf-8-sig"))
    if isinstance(raw, dict) and "segments" in raw:
        raw = raw["segments"]
    elif isinstance(raw, dict) and "entries" in raw:
        raw = raw["entries"]
    if not isinstance(raw, list):
        raise ValueError(f"{json_path.name} 顶层必须是 JSON 数组")

    offset = float(seg_meta["clip_offset_sec"])
    clip_dur = float(seg_meta["clip_duration_sec"])
    items = []
    for idx, row in enumerate(raw, 1):
        if not isinstance(row, dict):
            raise ValueError(f"{json_path.name} 第 {idx} 项不是 JSON 对象")
        text = str(row.get("text", "")).strip()
        if not text:
            continue
        # 兼容单条内多行合并为空格（保留原语整洁）
        text = re.sub(r"\s*\n+\s*", " ", text).strip()
        speaker, clean_text = normalize_speaker_tag(row.get("speaker"), text)
        if not clean_text:
            continue
        if multi_speaker and not speaker:
            raise ValueError(
                f"{json_path.name} 第 {idx} 项缺少说话人标签（多说话人模式要求每条必须指定 speaker，如 SPEAKER_00）"
            )
        ls = parse_time_to_sec(row["start"])
        le = parse_time_to_sec(row["end"])
        if le <= ls:
            raise ValueError(f"{json_path.name} 第 {idx} 项结束时间不大于开始时间: {row['start']} -> {row['end']}")
        # 防止模型局部时间轻微超出片段长度
        ls = max(0.0, min(ls, clip_dur))
        le = max(ls + 0.1, min(le, clip_dur + 0.5))
        items.append({
            "seg_index": seg_meta["seg_index"],
            "local_start": round(ls, 3),
            "local_end": round(le, 3),
            "start": round(offset + ls, 3),
            "end": round(offset + le, 3),
            "text": clean_text,
            "speaker": speaker if multi_speaker else None,
        })
    items.sort(key=lambda x: (x["start"], x["end"]))
    return items


def speech_key(text: str) -> str:
    # 只忽略大小写、空白差异和句末标点。保留数字、词界、正负号及单位。
    return " ".join(text.casefold().split()).rstrip(".!?,。！？，…")


def match_fraction(a: dict, b: dict, lo: float, hi: float) -> float:
    """只匹配相邻文件共有时段里的同一次发声。用较长句作分母，避免吞掉扩展句。"""
    common = min(a["end"], b["end"], hi) - max(a["start"], b["start"], lo)
    duration = max(a["end"] - a["start"], b["end"] - b["start"])
    if common <= 0 or common + 1e-9 < 0.70 * duration or a["speaker"] != b["speaker"]:
        return 0.0
    key = speech_key(a["text"])
    return common / duration if key and key == speech_key(b["text"]) else 0.0


def merge_all_segments(manifest: dict, seg_json_dir: Path, multi_speaker: bool = False) -> tuple[list[dict], list[dict]]:
    segments = manifest["segments"]
    video_dur = float(manifest["video"]["duration_sec"])
    groups = []
    reports = []
    for seg in segments:
        path = seg_json_dir / f"seg_{seg['seg_index']:03d}.json"
        if not path.is_file():
            raise FileNotFoundError(f"缺少第 {seg['seg_index']} 段的转录文件: {path}")
        groups.append(load_segment_items(path, seg, multi_speaker=multi_speaker))

    # 对照两份原始转录。只看两个文件实际共有的时间，不拿同一文件的句子互相去重。
    for i in range(1, len(segments)):
        prev, curr = segments[i - 1], segments[i]
        left, right = groups[i - 1], groups[i]
        cut = float(curr["own_start_sec"])
        lo = max(0.0, prev["clip_offset_sec"], curr["clip_offset_sec"])
        hi = min(video_dur, prev["clip_offset_sec"] + prev["clip_duration_sec"],
                 curr["clip_offset_sec"] + curr["clip_duration_sec"])
        before = [j for j, x in enumerate(left) if x["end"] > lo and x["start"] < hi]
        after = [k for k, x in enumerate(right) if x["end"] > lo and x["start"] < hi]
        pairs = {(j, k): score for j in before for k in after
                 if (score := match_fraction(left[j], right[k], lo, hi))}
        left_counts = Counter(j for j, _ in pairs)
        right_counts = Counter(k for _, k in pairs)
        drop_left, drop_right = set(), set()
        decisions = []
        for (j, k), score in pairs.items():
            if left_counts[j] != 1 or right_counts[k] != 1:
                continue
            a, b = left[j], right[k]
            if a["start"] < cut:
                keep, drop = a, b
                drop_right.add(k)
            else:
                keep, drop = b, a
                drop_left.add(j)
            decisions.append({"kept": keep, "removed": drop, "shared_fraction": round(score, 4),
                              "reason": "same_words_speaker_and_time"})

        # 互相矛盾的重叠转录留给模型回听，不靠裁短、顺延时间或文本相似度消解。
        conflicts = []
        for j in before:
            for k in after:
                a, b = left[j], right[k]
                if j in drop_left or k in drop_right:
                    continue
                if max(lo, a["start"], b["start"]) < min(hi, a["end"], b["end"]):
                    conflicts.append({"left": a, "right": b})
        unpaired = ([left[j] for j in before if j not in left_counts and left[j]["start"] >= cut]
                    + [right[k] for k in after if k not in right_counts and right[k]["start"] < cut])
        groups[i - 1] = [x for j, x in enumerate(left) if j not in drop_left]
        groups[i] = [x for k, x in enumerate(right) if k not in drop_right]
        reports.append({
            "boundary": f"seg_{prev['seg_index']:03d} -> seg_{curr['seg_index']:03d}",
            "nominal_boundary_sec": cut,
            "overlap_sec": [round(lo, 4), round(hi, 4)] if hi > lo else None,
            "skipped_overlap_items": len(decisions),
            "deduplicated": decisions,
            "unpaired": unpaired,
            "conflicts": conflicts,
        })

    merged = []
    for item in sorted((x for group in groups for x in group), key=lambda x: (x["start"], x["end"])):
        entry = {key: item[key] for key in ("seg_index", "start", "end", "text", "speaker")}
        entry["end"] = min(entry["end"], video_dur)
        if merged and entry["start"] < merged[-1]["end"]:
            # 冲突时不写 SRT，保留报告内的原始时间便于回听。
            if entry["seg_index"] == merged[-1]["seg_index"]:
                entry["start"] = merged[-1]["end"]
        if entry["end"] <= entry["start"]:
            raise ValueError(f"请复核第 {entry['seg_index']} 段的重叠或越界时间: {item}")
        merged.append(entry)
    if not merged:
        raise ValueError("合并结果为空：未解析到任何有效字幕条目")

    def preview(x):
        return {"time": f"{sec_to_srt_time(x['start'])} --> {sec_to_srt_time(x['end'])}",
                **({"speaker": x["speaker"]} if x["speaker"] else {}), "text": x["text"]}

    starts = [x["start"] for x in merged]
    for report in reports:
        pos = bisect_left(starts, report["nominal_boundary_sec"])
        gap = round(starts[pos] - merged[pos - 1]["end"], 3) if 0 < pos < len(merged) else None
        report.update(gap_sec=gap, gap_warning=gap is not None and gap > 4.0,
                      prev_tail=[preview(x) for x in merged[max(0, pos - 2):pos]],
                      next_head=[preview(x) for x in merged[pos:pos + 2]])
    return merged, reports


def render_srt(entries: list[dict], with_speaker: bool = False) -> str:
    blocks = []
    for idx, item in enumerate(entries, 1):
        line_text = f"[{item['speaker']}] {item['text']}" if (with_speaker and item.get("speaker")) else item["text"]
        blocks.append(
            f"{idx}\n"
            f"{sec_to_srt_time(item['start'])} --> {sec_to_srt_time(item['end'])}\n"
            f"{line_text}"
        )
    return "\n\n".join(blocks) + "\n"


def write_srt_safe(target: Path, content: str, overwrite: bool = False) -> Path:
    if overwrite:
        target.write_text(content, encoding="utf-8", newline="\n")
        return target
    candidate = target
    suffix = 2
    while True:
        try:
            with candidate.open("x", encoding="utf-8", newline="\n") as f:
                f.write(content)
            return candidate
        except FileExistsError:
            candidate = target.with_name(f"{target.stem}_{suffix}{target.suffix}")
            suffix += 1


def main() -> int:
    parser = argparse.ArgumentParser(description="将多模态分段转录 JSON 合并为全局绝对时间轴 SRT")
    parser.add_argument("manifest", type=Path, help="prepare_video_segments.py 生成的 manifest.json 路径")
    parser.add_argument("transcripts_dir", type=Path, help="存放 seg_000.json, seg_001.json... 的目录")
    parser.add_argument("-o", "--output", type=Path, help="输出纯净原语 SRT 路径（默认：<源视频目录>/<视频主名>_raw.srt）")
    parser.add_argument("--multi-speaker", action="store_true", help="启用多说话人模式：强制校验 speaker 并同时生成 _raw_speakers.srt 与 speaker_map.json")
    parser.add_argument("--speakers-output", type=Path, help="多说话人带标签原语 SRT 路径（默认：<源视频目录>/<视频主名>_raw_speakers.srt）")
    parser.add_argument("--speaker-map-out", type=Path, help="说话人编号映射 JSON 输出路径（默认：<manifest同目录>/speaker_map.json）")
    parser.add_argument("--overwrite", action="store_true", help="显式允许覆盖已有输出文件")
    args = parser.parse_args()

    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
        src_video = Path(manifest["video"]["path"])
        default_out = src_video.with_name(f"{src_video.stem}_raw.srt")
        out_target = args.output.expanduser().resolve() if args.output else default_out

        merged, boundary_reports = merge_all_segments(manifest, args.transcripts_dir, multi_speaker=args.multi_speaker)
        if any(b["conflicts"] for b in boundary_reports):
            print(json.dumps({"status": "review_required", "boundaries": boundary_reports,
                              "message": "请回听冲突区间，修正分段转录后重新合并。本次未写入字幕。"},
                             ensure_ascii=False, indent=2))
            return 2
        if any(a["end"] > b["start"] for a, b in zip(merged, merged[1:])):
            raise ValueError("存在超出相邻分段交界的时间冲突，请核对切片时间与字幕。")
        srt_text = render_srt(merged, with_speaker=False)
        written = write_srt_safe(out_target, srt_text, overwrite=args.overwrite)

        # 回读条数确认
        re_blocks = [b for b in written.read_text(encoding="utf-8").strip().split("\n\n") if b.strip()]
        if len(re_blocks) != len(merged):
            raise RuntimeError(f"回读条数不匹配: 写入 {len(merged)}，回读 {len(re_blocks)}")

        report = {
            "status": "merged",
            "multi_speaker": args.multi_speaker,
            "output": str(written),
            "total_entries": len(merged),
            "first_timestamp": f"{sec_to_srt_time(merged[0]['start'])} --> {sec_to_srt_time(merged[0]['end'])}",
            "last_timestamp": f"{sec_to_srt_time(merged[-1]['start'])} --> {sec_to_srt_time(merged[-1]['end'])}",
            "boundary_count": len(boundary_reports),
            "boundaries": boundary_reports,
        }

        if args.multi_speaker:
            default_sp_out = src_video.with_name(f"{src_video.stem}_raw_speakers.srt")
            sp_target = args.speakers_output.expanduser().resolve() if args.speakers_output else default_sp_out
            sp_srt_text = render_srt(merged, with_speaker=True)
            sp_written = write_srt_safe(sp_target, sp_srt_text, overwrite=args.overwrite)

            speaker_map = {str(idx): item["speaker"] for idx, item in enumerate(merged, 1)}
            map_target = (
                args.speaker_map_out.expanduser().resolve()
                if args.speaker_map_out
                else args.manifest.expanduser().resolve().with_name("speaker_map.json")
            )
            map_target.write_text(json.dumps(speaker_map, ensure_ascii=False, indent=2), encoding="utf-8")

            speaker_counts: dict[str, int] = {}
            for sp in speaker_map.values():
                speaker_counts[sp] = speaker_counts.get(sp, 0) + 1

            report["speakers_output"] = str(sp_written)
            report["speaker_map"] = str(map_target)
            report["speaker_counts"] = dict(sorted(speaker_counts.items()))

        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
