import sys
import os
import re

def polish_subtitles(srt_path, suffix="_polished"):
    """
    对翻译后的 SRT 文件进行标点符号规范化处理：
    1. 规范化逗号（，,）和句号（。.）：
       - 保留所有行中（句子中间）的逗号和句号，帮助长句断句阅读
       - 仅去除字幕行最末尾的逗号和句号，保持结尾画面清爽
    2. 将所有引号转为直角引号：
       - 中文双引号 "" 和英文双引号 "" → 「」
       - 中文单引号 '' 和英文单引号 '' → 『』
    时间轴和序号保持不变。
    """
    if not os.path.exists(srt_path):
        print(f"Error: SRT file not found: {srt_path}")
        return

    with open(srt_path, 'r', encoding='utf-8-sig') as f:
        content = f.read()

    blocks = content.strip().split('\n\n')
    fix_count = 0

    for i, block in enumerate(blocks):
        lines = block.split('\n')
        if len(lines) >= 3:
            # 只处理第3行及之后的文本行
            for j in range(2, len(lines)):
                original = lines[j]
                text = original

                # 1. 规范化逗号和句号（保留行中标点，仅去除行尾的逗号和句号）
                text = text.strip()
                while text.endswith(('，', '。', ',', '.')):
                    text = text[:-1].strip()

                # 2. 转换双引号为直角引号「」
                # 处理中文双引号
                text = text.replace('\u201c', '「')  # "
                text = text.replace('\u201d', '」')  # "
                # 处理英文双引号（成对替换）
                quote_count = text.count('"')
                if quote_count >= 2 and quote_count % 2 == 0:
                    first = True
                    result = []
                    for ch in text:
                        if ch == '"':
                            result.append('「' if first else '」')
                            first = not first
                        else:
                            result.append(ch)
                    text = ''.join(result)

                # 3. 转换单引号为直角引号『』
                # 处理中文单引号
                text = text.replace('\u2018', '『')  # '
                text = text.replace('\u2019', '』')  # '
                # 处理英文单引号（成对替换，注意要避开撇号如 don't）
                # 只处理明显成对出现的情况
                single_positions = [m.start() for m in re.finditer(r"(?<!\w)'|'(?!\w)", text)]
                if len(single_positions) >= 2 and len(single_positions) % 2 == 0:
                    text_list = list(text)
                    for k, pos in enumerate(single_positions):
                        text_list[pos] = '『' if k % 2 == 0 else '』'
                    text = ''.join(text_list)

                if text != original:
                    lines[j] = text
                    fix_count += 1

            blocks[i] = '\n'.join(lines)

    base, ext = os.path.splitext(srt_path)
    out_path = f"{base}{suffix}{ext}"

    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('\n\n'.join(blocks) + '\n')

    print(f"Success! Polished {fix_count} subtitle line(s).")
    print(f"Polished file saved to: {out_path}")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python polish_punctuation.py <input.srt> [suffix]")
        print("  suffix: optional, default is '_polished'. Example: '_final'")
        sys.exit(1)

    suffix = sys.argv[2] if len(sys.argv) > 2 else "_polished"
    polish_subtitles(sys.argv[1], suffix)
