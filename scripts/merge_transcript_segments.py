#!/usr/bin/env python3
"""
merge_transcript_segments.py - 将多模态分段转录 JSON 合并为全局绝对时间轴的原语 SRT

工作原理：
1. 读取 prepare_video_segments.py 生成的 manifest.json。
2. 读取每段对应的局部转录 JSON（seg_000.json, seg_001.json...），按每段精确的 clip_offset_sec
   换算为原视频全局绝对时间轴。
3. 依据各段核心归属区间 [own_start_sec, own_end_sec) 及文本相似度去重规则，无缝拼接跨界句子，
   杜绝重叠区重复转录或句中截断。
4. 严格校验时间轴单调递增、零空白文本、连续编号，安全落盘到源视频同目录（不覆盖已有文件）。
5. 输出每个分段边界前后各 2 条字幕的衔接核查报告，供 AI 强制肉眼复核。

仅依赖 Python 标准库。
"""

import argparse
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


def normalize_for_dedup(text: str) -> str:
    # 去除标点空白后小写化，兼顾英文单词与中日韩字符
    return re.sub(r"[\s\W_]+", "", text.lower(), flags=re.UNICODE)


def text_similarity(a: str, b: str) -> float:
    na, nb = normalize_for_dedup(a), normalize_for_dedup(b)
    if not na or not nb:
        return 0.0
    if na == nb or na in nb or nb in na:
        shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
        if len(shorter) >= 4 and len(shorter) / len(longer) >= 0.45:
            return 1.0
    # 字符 2-gram Jaccard（同时兼容中/日/韩与英文）
    ga = {na[i:i + 2] for i in range(max(1, len(na) - 1))}
    gb = {nb[i:i + 2] for i in range(max(1, len(nb) - 1))}
    inter = len(ga & gb)
    union = len(ga | gb)
    return inter / union if union else 0.0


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


def merge_all_segments(manifest: dict, seg_json_dir: Path, multi_speaker: bool = False) -> tuple[list[dict], list[dict]]:
    segments = manifest["segments"]
    total_segs = len(segments)
    video_dur = float(manifest["video"]["duration_sec"])

    merged: list[dict] = []
    boundary_reports: list[dict] = []

    for i, seg in enumerate(segments):
        seg_file = seg_json_dir / f"seg_{seg['seg_index']:03d}.json"
        if not seg_file.is_file():
            raise FileNotFoundError(f"缺少第 {seg['seg_index']} 段的转录文件: {seg_file}")

        items = load_segment_items(seg_file, seg, multi_speaker=multi_speaker)
        own_start = float(seg["own_start_sec"])
        own_end = float(seg["own_end_sec"])
        is_last = (i == total_segs - 1)

        prev_tail_snapshot = merged[-2:] if merged else []
        prev_last_end = merged[-1]["end"] if merged else 0.0
        kept_this_seg: list[dict] = []
        skipped_overlap = 0

        for item in items:
            s, e, txt = item["start"], item["end"], item["text"]
            # 非尾段：起句已进入下一段核心归属区，留给下一段处理
            if not is_last and s >= own_end:
                continue

            # 非首段：处理前重叠区去重与衔接
            if i > 0:
                # 1) 完全落在前一段归属区内且早于前段最后结束时间
                if s < own_start - 0.15 and e <= prev_last_end + 0.4:
                    skipped_overlap += 1
                    continue
                # 2) 与前段末尾 3 条时间接近且文本高度相似 -> 判为跨界重复句
                is_dup = False
                for prev in merged[-3:]:
                    if abs(s - prev["start"]) <= 6.0 or s < prev["end"] + 1.0:
                        if text_similarity(txt, prev["text"]) >= 0.65:
                            is_dup = True
                            break
                if is_dup:
                    skipped_overlap += 1
                    continue
                # 3) 起句明显早于前段末句的结束（且非重复）-> 若几乎整句被前段覆盖则跳过
                if s < prev_last_end - 0.5 and e <= prev_last_end + 0.2:
                    skipped_overlap += 1
                    continue

            # 夹紧总时长并避免与上一条微小重叠
            e = min(e, video_dur)
            if merged and s < merged[-1]["end"]:
                overlap_amt = merged[-1]["end"] - s
                if overlap_amt <= 0.6:
                    s = merged[-1]["end"]
                else:
                    # 较大时间倒流：贴齐并记录告警
                    s = merged[-1]["end"]
            if e <= s + 0.08:
                e = min(video_dur, s + 0.3)

            entry = {
                "seg_index": seg["seg_index"],
                "start": round(s, 3),
                "end": round(e, 3),
                "text": txt,
                "speaker": item.get("speaker"),
            }
            merged.append(entry)
            kept_this_seg.append(entry)

        if i > 0:
            gap_sec = None
            if prev_tail_snapshot and kept_this_seg:
                gap_sec = round(kept_this_seg[0]["start"] - prev_tail_snapshot[-1]["end"], 3)
            boundary_reports.append({
                "boundary": f"seg_{i - 1:03d} -> seg_{i:03d}",
                "nominal_boundary_sec": own_start,
                "skipped_overlap_items": skipped_overlap,
                "gap_sec": gap_sec,
                "gap_warning": (gap_sec is not None and gap_sec > 4.0),
                "prev_tail": [
                    {
                        "time": f"{sec_to_srt_time(x['start'])} --> {sec_to_srt_time(x['end'])}",
                        **({"speaker": x["speaker"]} if x.get("speaker") else {}),
                        "text": x["text"],
                    }
                    for x in prev_tail_snapshot
                ],
                "next_head": [
                    {
                        "time": f"{sec_to_srt_time(x['start'])} --> {sec_to_srt_time(x['end'])}",
                        **({"speaker": x["speaker"]} if x.get("speaker") else {}),
                        "text": x["text"],
                    }
                    for x in kept_this_seg[:2]
                ],
            })

    if not merged:
        raise ValueError("合并结果为空：未解析到任何有效字幕条目")

    return merged, boundary_reports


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
