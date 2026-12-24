import sys
import json
import os

def apply_translations(srt_path, json_path, suffix="_translated", allow_partial=False):
    """
    读取原始 SRT 文件和翻译 JSON 文件，将指定字幕条目的文本整体替换为翻译后的文本。
    时间轴和序号保持不变。

    JSON 格式：
    [
        {"id": 1, "translated": "翻译后的中文文本"},
        {"id": 2, "translated": "翻译后的中文文本"}
    ]
    """
    if not os.path.exists(srt_path):
        print(f"Error: SRT file not found: {srt_path}")
        return
    if not os.path.exists(json_path):
        print(f"Error: JSON file not found: {json_path}")
        return

    with open(json_path, 'r', encoding='utf-8-sig') as f:
        translations = json.load(f)

    # 构建查找字典 {str(id): translated_text}
    trans_dict = {}
    for t in translations:
        trans_dict[str(t['id'])] = t['translated']

    with open(srt_path, 'r', encoding='utf-8-sig') as f:
        content = f.read()

    blocks = content.strip().split('\n\n')

    # 统计 SRT 中有效字幕块的总数（至少包含序号、时间轴、文本三行）
    srt_ids = []
    for block in blocks:
        lines = block.split('\n')
        if len(lines) >= 3:
            srt_ids.append(lines[0].strip())
    total_srt = len(srt_ids)

    # ===== 校验 1：JSON 条数必须等于 SRT 总条数 =====
    total_json = len(trans_dict)
    if not allow_partial and total_json != total_srt:
        print(f"ERROR: Count mismatch! SRT has {total_srt} subtitles, but JSON has {total_json} entries.")
        missing_in_json = [sid for sid in srt_ids if sid not in trans_dict]
        if missing_in_json:
            print(f"  Missing subtitle IDs in JSON: {', '.join(missing_in_json[:20])}")
            if len(missing_in_json) > 20:
                print(f"  ... and {len(missing_in_json) - 20} more.")
        extra_in_json = [jid for jid in trans_dict if jid not in srt_ids]
        if extra_in_json:
            print(f"  Extra IDs in JSON not found in SRT: {', '.join(extra_in_json[:20])}")
        sys.exit(1)

    # ===== 校验 2：JSON 中不能有空白译文 =====
    blank_ids = [tid for tid, text in trans_dict.items() if not text or not text.strip()]
    if blank_ids:
        print(f"ERROR: Found {len(blank_ids)} blank/empty translation(s) in JSON!")
        print(f"  Blank subtitle IDs: {', '.join(blank_ids[:20])}")
        sys.exit(1)

    # ===== 执行替换 =====
    applied_count = 0

    for i, block in enumerate(blocks):
        lines = block.split('\n')
        if len(lines) >= 3:
            idx = lines[0].strip()
            if idx in trans_dict:
                lines[2:] = [trans_dict[idx]]
                blocks[i] = '\n'.join(lines)
                applied_count += 1

    base, ext = os.path.splitext(srt_path)
    out_path = f"{base}{suffix}{ext}"

    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('\n\n'.join(blocks) + '\n')

    print(f"Success! Translated {applied_count}/{total_srt} subtitles. (100% coverage)")
    print(f"Translated file saved to: {out_path}")

if __name__ == "__main__":
    allow_partial = False
    if "--partial" in sys.argv:
        allow_partial = True
        sys.argv.remove("--partial")

    if len(sys.argv) < 3:
        print("Usage: python apply_translations.py <input.srt> <translations.json> [suffix] [--partial]")
        print("  suffix: optional, default is '_translated'. Example: '_cn'")
        sys.exit(1)

    suffix = sys.argv[3] if len(sys.argv) > 3 else "_translated"
    apply_translations(sys.argv[1], sys.argv[2], suffix, allow_partial)
