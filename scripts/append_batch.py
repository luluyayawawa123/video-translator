import sys
import json
import os

if len(sys.argv) != 3:
    print("Usage: python append_batch.py <batch_json> <main_json>")
    sys.exit(1)

batch_file, main_file = sys.argv[1], sys.argv[2]

with open(batch_file, 'r', encoding='utf-8-sig') as f:
    batch_data = json.load(f)

if os.path.exists(main_file):
    with open(main_file, 'r', encoding='utf-8-sig') as f:
        main_data = json.load(f)
else:
    main_data = []

main_data.extend(batch_data)

with open(main_file, 'w', encoding='utf-8') as f:
    json.dump(main_data, f, ensure_ascii=False, indent=2)

print(f"Appended {len(batch_data)} records. Total: {len(main_data)}.")
