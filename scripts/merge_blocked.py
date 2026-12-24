"""
merge_blocked.py — merge blocked-user lists from parallel send shards.

Each send shard writes its own blocked-*.json artifact (or, locally, files
under a directory). This script merges them — plus the existing
data/blocked_users.json — into a single deduplicated data/blocked_users.json.

Usage (GitHub Actions finalize job, after download-artifact of all shards):
    python scripts/merge_blocked.py blocked-artifacts/ [--out data/blocked_users.json]

Usage (local):
    python scripts/merge_blocked.py data/blocked-shards/
"""
import json
import os
import sys
from datetime import datetime, timezone


def _read_ids(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        ids = data.get("chat_ids", []) if isinstance(data, dict) else data
        return {str(x) for x in ids}
    except Exception:
        return set()


def merge(input_dir, out_path):
    merged = _read_ids(out_path)
    if not os.path.isdir(input_dir):
        print(f"No blocked-artifact directory {input_dir}; keeping existing file "
              f"({len(merged)} blocked user(s))")
        return len(merged)
    found = False
    for root, _, files in os.walk(input_dir):
        for name in files:
            if name.endswith(".json"):
                found = True
                merged |= _read_ids(os.path.join(root, name))
    if not found:
        print(f"No blocked-user files in {input_dir}; keeping existing file "
              f"({len(merged)} blocked user(s))")
        return len(merged)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    payload = {"chat_ids": sorted(merged, key=lambda x: int(x) if x.isdigit() else x),
               "updated_at": datetime.now(timezone.utc).isoformat(),
               "note": "Users who blocked the bot (Telegram 403). Skipped on later runs."}
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, out_path)
    print(f"Merged {len(merged)} blocked user(s) into {out_path}")
    return len(merged)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    out = sys.argv[2] if len(sys.argv) > 2 else "data/blocked_users.json"
    merge(sys.argv[1], out)
