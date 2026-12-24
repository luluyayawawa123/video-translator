#!/usr/bin/env python3
"""Standalone SRT merger; text rules extracted from independent_bilingual_translator.py."""

import argparse
import codecs
import json
from pathlib import Path
import re
import sys


# Text rules copied verbatim from the original standalone bilingual converter.

def normalize_subtitle_text(text: str) -> str:
    """规范化字幕文本，将多行合并为尽可能少的行"""
    # 移除多余的空白字符
    text = text.strip()
    
    # 将换行符替换为空格，然后清理多余空格
    text = re.sub(r'\n+', ' ', text)
    text = re.sub(r'\s+', ' ', text)
    
    return text


def clean_translation_result(translation: str, original: str) -> str:
    """智能清理翻译结果，保留译文中的英文内容"""
    translation = translation.strip()
    original = original.strip()
    
    if translation == original:
        return ""
    
    # 方法1: 如果原文完全包含在翻译中，直接替换
    if original in translation:
        result = translation.replace(original, '', 1).strip()
        # 清理开头可能的标点和空格
        result = result.lstrip(' \t.,!?;:"""\'\'')
        if result:
            return result
    
    # 方法2: 按单词智能分割（保留译文中的英文）
    # 检查是否是"原文 译文"的简单格式
    if translation.startswith(original):
        # 如果翻译以原文开头，取原文后面的部分
        result = translation[len(original):].strip()
        # 清理开头的标点符号
        result = result.lstrip(' \t.,!?;:"""\'\'')
        if result:
            return result
    
    # 方法3: 智能识别混合内容
    # 尝试找到原文结束的位置
    original_words = original.lower().split()
    translation_words = translation.split()
    
    # 查找原文在翻译中的位置
    for i in range(len(translation_words) - len(original_words) + 1):
        # 检查从位置i开始是否匹配原文
        match = True
        for j, orig_word in enumerate(original_words):
            if i + j >= len(translation_words):
                match = False
                break
            trans_word = translation_words[i + j].lower().strip('.,!?;:"""\'\'')
            if trans_word != orig_word.lower().strip('.,!?;:"""\'\''):
                match = False
                break
        
        if match:
            # 找到匹配，取原文后面的所有内容作为译文
            remaining_words = translation_words[i + len(original_words):]
            if remaining_words:
                return ' '.join(remaining_words).strip()
    
    # 方法4: 如果都没找到明确的分割点，检查是否包含中文
    # 如果包含中文，说明是译文，直接返回
    if re.search(r'[\u4e00-\u9fff]', translation):
        return translation
    
    # 方法5: 最后的保护措施 - 如果译文明显比原文长，可能是正确的
    if len(translation) > len(original) * 1.2:  # 译文比原文长20%以上
        return translation
    
    # 如果所有方法都失败，返回原始翻译（保守处理）
    return translation


TIME_LINE = re.compile(
    r"(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})"
)


def time_milliseconds(value):
    hours, minutes, seconds, milliseconds = map(int, re.split(r"[:,]", value))
    if minutes >= 60 or seconds >= 60:
        raise ValueError(f"无效时间戳：{value}")
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + milliseconds


def parse_content(content, label):
    content = content.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not content:
        raise ValueError(f"字幕为空：{label}")
    entries = []
    seen = set()
    for block_index, block in enumerate(re.split(r"\n(?:[ \t]*\n)+", content), 1):
        lines = block.splitlines()
        if len(lines) < 3 or not re.fullmatch(r"[0-9]+", lines[0].strip()):
            raise ValueError(f"{label} 第 {block_index} 块不是完整 SRT 条目")
        number = int(lines[0].strip())
        if number in seen:
            raise ValueError(f"{label} 存在重复编号：{number}")
        match = TIME_LINE.fullmatch(lines[1].strip())
        if not match:
            raise ValueError(f"{label} 编号 {number} 的时间行格式错误")
        start, end = match.groups()
        if time_milliseconds(start) > time_milliseconds(end):
            raise ValueError(f"{label} 编号 {number} 的结束时间早于开始时间")
        text = "\n".join(lines[2:]).strip()
        if not text:
            raise ValueError(f"{label} 编号 {number} 的文本为空")
        for index in range(2, len(lines) - 1):
            if re.fullmatch(r"[0-9]+", lines[index].strip()) and TIME_LINE.fullmatch(lines[index + 1].strip()):
                raise ValueError(f"{label} 编号 {number} 后缺少条目分隔空行")
        seen.add(number)
        entries.append({"number": number, "start_time": start, "end_time": end, "content": text})
    return entries


def read_srt(path):
    data = path.read_bytes()
    encoding = "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    try:
        return parse_content(data.decode(encoding), str(path))
    except UnicodeError as exc:
        raise ValueError(f"无法以 {encoding} 解码 {path}，请确认编码并制作转码副本") from exc


def prepare(original, translated):
    if len(original) != len(translated):
        raise ValueError(f"条目数量不匹配：原文 {len(original)} 条，译文 {len(translated)} 条")
    merged = []
    changed_times = 0
    original_only = []
    for position, (orig, trans) in enumerate(zip(original, translated), 1):
        if orig["number"] != trans["number"]:
            raise ValueError(
                f"第 {position} 条编号不匹配：原文 {orig['number']}，译文 {trans['number']}"
            )
        cleaned = clean_translation_result(trans["content"], orig["content"])
        english = normalize_subtitle_text(orig["content"])
        text = f"{english}\n{cleaned}".rstrip()
        merged.append({**trans, "content": text})
        changed_times += (orig["start_time"], orig["end_time"]) != (trans["start_time"], trans["end_time"])
        if not cleaned:
            original_only.append(trans["number"])
    content = "\n\n".join(
        f"{entry['number']}\n{entry['start_time']} --> {entry['end_time']}\n{entry['content']}"
        for entry in merged
    ) + "\n"
    if parse_content(content, "待写入双语字幕") != merged:
        raise ValueError("双语内容回读验证失败，未写入输出文件")
    return content, changed_times, original_only


def write_new_output(translated_path, explicit_output, content):
    candidate = explicit_output or translated_path.with_name(f"{translated_path.stem}_双语.srt")
    suffix = 2
    while True:
        try:
            handle = candidate.open("x", encoding="utf-8", newline="\n")
        except FileExistsError:
            if explicit_output:
                raise ValueError(f"输出已存在，未覆盖：{candidate}")
            candidate = translated_path.with_name(f"{translated_path.stem}_双语_{suffix}.srt")
            suffix += 1
            continue
        try:
            with handle:
                handle.write(content)
        except BaseException:
            candidate.unlink(missing_ok=True)
            raise
        return candidate


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="按原软件规则合并英文与中文 SRT，不覆盖已有文件。")
    parser.add_argument("original", type=Path, help="原始英文 SRT")
    parser.add_argument("translated", type=Path, help="最终中文 SRT")
    parser.add_argument("output", nargs="?", type=Path, help="可选输出路径")
    parser.add_argument("--check-only", action="store_true", help="仅检查输入，不写文件")
    args = parser.parse_args()
    original_path = args.original.expanduser().absolute()
    translated_path = args.translated.expanduser().absolute()
    output_path = args.output.expanduser().absolute() if args.output is not None else None
    planned_output = output_path or translated_path.with_name(f"{translated_path.stem}_双语.srt")
    report = {
        "status": "error",
        "original": str(original_path),
        "translated": str(translated_path),
        "planned_output": str(planned_output),
        "output": None,
        "original_entries": None,
        "translated_entries": None,
        "entries": 0,
        "changed_timestamps": None,
        "original_only_ids": None,
        "stage": "检查输入路径",
    }
    try:
        original_path = original_path.resolve(strict=True)
        report["original"] = str(original_path)
        translated_path = translated_path.resolve(strict=True)
        report["translated"] = str(translated_path)
        if original_path == translated_path or original_path.samefile(translated_path):
            raise ValueError("原文和译文必须是两个不同文件")
        output_path = output_path.resolve() if output_path is not None else None
        report["planned_output"] = str(output_path or translated_path.with_name(f"{translated_path.stem}_双语.srt"))
        if output_path in (original_path, translated_path):
            raise ValueError("输出不能是原文或译文文件")
        report["stage"] = "读取原文"
        original = read_srt(original_path)
        report["original_entries"] = len(original)
        report["stage"] = "读取译文"
        translated = read_srt(translated_path)
        report["translated_entries"] = len(translated)
        report["stage"] = "校验与合并"
        content, changed_times, original_only = prepare(original, translated)
        report["changed_timestamps"] = changed_times
        report["original_only_ids"] = original_only
        report["stage"] = "写入输出" if not args.check_only else "完成校验"
        written = None if args.check_only else write_new_output(translated_path, output_path, content)
        report.update({
            "status": "checked" if args.check_only else "merged",
            "output": str(written) if written else None,
            "entries": len(original),
            "stage": "完成校验" if args.check_only else "合并完成",
        })
        if written:
            report["planned_output"] = str(written)
        print(json.dumps(report, ensure_ascii=False))
        return 0
    except (OSError, ValueError) as exc:
        report["error"] = str(exc)
        print(json.dumps(report, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
