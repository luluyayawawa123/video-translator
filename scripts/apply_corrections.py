import sys
import json
import os

def apply_corrections(srt_path, json_path):
    if not os.path.exists(srt_path):
        print(f"Error: SRT file not found: {srt_path}")
        return
    if not os.path.exists(json_path):
        print(f"Error: JSON file not found: {json_path}")
        return

    with open(json_path, 'r', encoding='utf-8-sig') as f:
        corrections = json.load(f)

    # create a lookup dict {str(id): {original: corrected, ...}}
    corr_dict = {}
    for c in corrections:
        idx = str(c['id'])
        if idx not in corr_dict:
            corr_dict[idx] = []
        corr_dict[idx].append((c['original'], c['corrected']))

    with open(srt_path, 'r', encoding='utf-8-sig') as f:
        content = f.read()

    blocks = content.strip().split('\n\n')
    applied_count = 0

    for i, block in enumerate(blocks):
        lines = block.split('\n')
        if len(lines) >= 3:
            idx = lines[0].strip()
            if idx in corr_dict:
                text = '\n'.join(lines[2:])
                for orig, corr in corr_dict[idx]:
                    if orig in text:
                        text = text.replace(orig, corr)
                        applied_count += 1
                    else:
                        print(f"Warning: original text '{orig}' not found in subtitle #{idx}")
                lines[2:] = text.split('\n')
                blocks[i] = '\n'.join(lines)

    base, ext = os.path.splitext(srt_path)
    out_path = f"{base}_corrected{ext}"
    
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('\n\n'.join(blocks) + '\n')

    print(f"Success! Applied {applied_count} corrections.")
    print(f"Corrected file saved to: {out_path}")

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python apply_corrections.py <input.srt> <corrections.json>")
        sys.exit(1)
    apply_corrections(sys.argv[1], sys.argv[2])
