#!/usr/bin/env python3
"""Copy result files with AWS account IDs replaced by 111122223333, for sharing or publishing.

New journals are masked when they're archived (v0.2.1, MASK_ACCOUNT_IDS). Use this for files written
before v0.2.1, and for exports such as the Runs table, which hold ARNs too.

  python scripts/mask_account_ids.py results --out results-masked --account-id 123456789012

Every .json, .csv, .md and .txt file under SOURCE is copied to OUT with account IDs in ARNs and ECR hosts,
plus each --account-id, replaced. Other files are copied unchanged. The source isn't modified.
"""
import argparse
import os
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from gameday import masking  # noqa: E402

TEXT = (".json", ".csv", ".md", ".txt", ".yaml", ".yml", ".html")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Copy result files with account IDs masked.")
    ap.add_argument("source")
    ap.add_argument("--out", required=True)
    ap.add_argument("--account-id", action="append", default=[])
    a = ap.parse_args(argv)
    if os.path.abspath(a.out) == os.path.abspath(a.source):
        ap.error("--out must be a different folder")
    total = files = 0
    for root, _dirs, names in os.walk(a.source):
        for name in names:
            src = os.path.join(root, name)
            dst = os.path.join(a.out, os.path.relpath(src, a.source))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if name.lower().endswith(TEXT):
                with open(src, encoding="utf-8", errors="surrogateescape") as f:
                    text, n = masking.mask_text(f.read(), a.account_id)
                with open(dst, "w", encoding="utf-8", errors="surrogateescape") as f:
                    f.write(text)
                total += n
                files += 1
            else:
                shutil.copy2(src, dst)
    print(f"masked {total} account ID occurrences in {files} files -> {a.out}")
    return total


if __name__ == "__main__":
    main()
