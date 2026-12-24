import sys
import re

def parse_srt(filename):
    with open(filename, 'r', encoding='utf-8-sig') as f:
        content = f.read()
    blocks = re.split(r'\n\n+', content.strip())
    res = {}
    for b in blocks:
        lines = b.split('\n')
        if len(lines) >= 3:
            idx = int(lines[0].strip())
            text = ' '.join(lines[2:])
            res[idx] = text
    return res

if len(sys.argv) != 4:
    print("Usage: python generate_alignment.py <en_srt> <zh_srt> <out_txt>")
    sys.exit(1)

en_srt, zh_srt, out_txt = sys.argv[1], sys.argv[2], sys.argv[3]

en_data = parse_srt(en_srt)
zh_data = parse_srt(zh_srt)

with open(out_txt, 'w', encoding='utf-8') as f:
    for idx in sorted(en_data.keys()):
        f.write(f'[{idx}]\nEN: {en_data[idx]}\nZH: {zh_data.get(idx, "")}\n\n')
print(f"Alignment generated successfully at: {out_txt}")
