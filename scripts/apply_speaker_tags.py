#!/usr/bin/env python3
"""
apply_speaker_tags.py - 将 speaker_map.json 精确注入单语 SRT，生成适配 srt2audio-minimax-multi 的多说话人配音字幕

兼容校验规则（严格对齐 srt2audio-minimax-multi 的 srt_parser.py）：
- 每条字幕正文最开头添加 `[SPEAKER_XX] `（半角中括号 + 大写 SPEAKER_ + 两位数字 + 1 个半角空格）
- 解析正则与 srt_parser.py 完全一致：r'\\[SPEAKER_(\\d+)\\]\\s*'
- 强制校验：输入必须是单语 SRT（禁止误将双语 SRT 注入说话人标签供配音）、100% 逐条带有效标签、零漏标、零重复标签、时间轴与序号完全不变。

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

TIME_LINE_RE = re.compile(r"^\d{2}:\d{2}:\d{2},\d{3}\s*-->\s*\d{2}:\d{2}:\d{2},\d{3}$")
SPEAKER_ID_RE = re.compile(r"^SPEAKER_(\d+)$", re.IGNORECASE)
# 与 srt2audio-minimax-multi 的 srt_parser.py 保持完全一致
SRT2AUDIO_SPEAKER_RE = re.compile(r"\[SPEAKER_(\d+)\]\s*")


def parse_srt(path: Path) -> list[dict]:
    content = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not content:
        raise ValueError(f"SRT 文件为空: {path}")
    entries = []
    seen = set()
    for block_idx, block in enumerate(re.split(r"\n(?:[ \t]*\n)+", content), 1):
        lines = block.splitlines()
        if len(lines) < 3 or not re.fullmatch(r"\d+", lines[0].strip()):
            raise ValueError(f"第 {block_idx} 块不是完整 SRT 条目")
        num = int(lines[0].strip())
        if num in seen:
            raise ValueError(f"存在重复序号: {num}")
        time_line = lines[1].strip()
        if not TIME_LINE_RE.fullmatch(time_line):
            raise ValueError(f"序号 {num} 的时间轴格式错误: {time_line}")
        text_lines = [ln.strip() for ln in lines[2:] if ln.strip()]
        if not text_lines:
            raise ValueError(f"序号 {num} 文本为空")
        seen.add(num)
        entries.append({
            "id": num,
            "time": time_line,
            "lines": text_lines,
        })
    return entries


def normalize_speaker(val: str) -> str:
    s = str(val).strip().strip("[]() ").upper()
    m = SPEAKER_ID_RE.fullmatch(s)
    if m:
        return f"SPEAKER_{int(m.group(1)):02d}"
    if re.fullmatch(r"\d+", s):
        return f"SPEAKER_{int(s):02d}"
    raise ValueError(f"非法说话人标签: {val!r}")


def looks_bilingual(lines: list[str]) -> bool:
    """检测是否误传了双语 SRT（如一行纯英文 + 一行含中文）。"""
    if len(lines) < 2:
        return False
    has_zh_line = any(re.search(r"[\u4e00-\u9fff]", ln) for ln in lines)
    has_en_only_line = any(
        re.search(r"[A-Za-z]{3,}", ln) and not re.search(r"[\u4e00-\u9fff]", ln)
        for ln in lines
    )
    return has_zh_line and has_en_only_line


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
    parser = argparse.ArgumentParser(description="将 speaker_map.json 注入单语 SRT 生成配音用多说话人字幕")
    parser.add_argument("input_srt", type=Path, help="无标签单语 SRT 路径（如最终中文 _zh_final.srt 或纠错后原语 SRT）")
    parser.add_argument("speaker_map", type=Path, help="merge_transcript_segments.py 生成的 speaker_map.json")
    parser.add_argument("output_srt", type=Path, help="输出带 [SPEAKER_XX] 标签的单语 SRT 路径")
    parser.add_argument("--overwrite", action="store_true", help="显式允许覆盖已有输出文件")
    args = parser.parse_args()

    try:
        in_path = args.input_srt.expanduser().resolve(strict=True)
        map_path = args.speaker_map.expanduser().resolve(strict=True)
        out_path = args.output_srt.expanduser().resolve()
        if out_path == in_path:
            raise ValueError("输出路径不能与输入 SRT 相同")

        entries = parse_srt(in_path)
        raw_map = json.loads(map_path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw_map, dict):
            raise ValueError("speaker_map.json 顶层必须是对象 {id: SPEAKER_XX}")

        # 双语误传拦截
        bilingual_ids = [e["id"] for e in entries if looks_bilingual(e["lines"])]
        if len(bilingual_ids) >= max(2, int(len(entries) * 0.2)):
            raise ValueError(
                f"检测到输入疑似为双语 SRT（如序号 {bilingual_ids[:5]}）。多说话人配音文件必须基于单语字幕生成！"
            )

        # 序号一一对应校验
        srt_ids = {str(e["id"]) for e in entries}
        map_ids = {str(k) for k in raw_map.keys()}
        missing = sorted(srt_ids - map_ids, key=int)
        if missing:
            raise ValueError(f"speaker_map 缺少以下序号的说话人映射（禁止漏标）: {missing[:20]}")

        blocks = []
        speaker_counts: dict[str, int] = {}
        for e in entries:
            sp = normalize_speaker(raw_map[str(e["id"])])
            speaker_counts[sp] = speaker_counts.get(sp, 0) + 1
            # 合并单语多行为单行，同时去除可能误残留的旧 [SPEAKER_XX] 防止双重标签
            joined = " ".join(e["lines"]).strip()
            clean = SRT2AUDIO_SPEAKER_RE.sub("", joined).strip()
            if not clean:
                raise ValueError(f"序号 {e['id']} 去除标签后正文为空")
            tagged = f"[{sp}] {clean}"
            blocks.append(f"{e['id']}\n{e['time']}\n{tagged}")

        content = "\n\n".join(blocks) + "\n"

        # 落盘前按 srt2audio-minimax-multi 同款正则回读校验
        re_entries = parse_srt(in_path)  # 确保原输入结构不变
        out_blocks = content.strip().split("\n\n")
        if len(out_blocks) != len(re_entries):
            raise RuntimeError("条数校验不一致")
        for b in out_blocks:
            b_lines = b.splitlines()
            body = "\n".join(b_lines[2:]).strip()
            m = SRT2AUDIO_SPEAKER_RE.match(body)
            if not m:
                raise RuntimeError(f"srt2audio 正则回读校验失败，条目未匹配开头标签: {body[:40]}")
            rest = SRT2AUDIO_SPEAKER_RE.sub("", body).strip()
            if not rest:
                raise RuntimeError(f"srt2audio 正则回读校验失败，剥离标签后正文为空: {body[:40]}")

        written = write_srt_safe(out_path, content, overwrite=args.overwrite)
        report = {
            "status": "tagged",
            "input": str(in_path),
            "speaker_map": str(map_path),
            "output": str(written),
            "entries": len(entries),
            "speakers": dict(sorted(speaker_counts.items())),
            "srt2audio_regex_verified": True,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
