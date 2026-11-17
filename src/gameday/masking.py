"""Mask AWS account IDs before journals leave the account (v0.2.1).

DevOps Agent journals quote ARNs, alarm names and log lines, so every archived journal carries the account
ID (about 2,200 times across the November rounds). mask() finds account IDs in ARNs and ECR registry hosts,
adds any IDs you pass, and replaces every standalone occurrence with a documentation placeholder.
"""
from __future__ import annotations

import json
import re
from typing import Iterable

PLACEHOLDER = "111122223333"
_ARN = re.compile(r"arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:(\d{12}):")
_ECR = re.compile(r"(?<!\d)(\d{12})\.dkr\.ecr\.")


def account_ids(text: str, extra: Iterable[str] = ()) -> set[str]:
    ids = set(_ARN.findall(text)) | set(_ECR.findall(text)) | {e for e in extra if e and re.fullmatch(r"\d{12}", e)}
    ids.discard(PLACEHOLDER)
    return ids


def mask_text(text: str, extra: Iterable[str] = (), placeholder: str = PLACEHOLDER) -> tuple[str, int]:
    """Return (masked text, number of replacements)."""
    total = 0
    for acct in sorted(account_ids(text, extra)):
        text, n = re.subn(rf"(?<!\d){acct}(?!\d)", placeholder, text)
        total += n
    return text, total


def mask(obj, extra: Iterable[str] = (), placeholder: str = PLACEHOLDER):
    """Mask a JSON-serialisable object. Returns (masked object, number of replacements)."""
    text, n = mask_text(json.dumps(obj, default=str), extra, placeholder)
    return json.loads(text), n
