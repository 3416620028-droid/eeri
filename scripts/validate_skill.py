#!/usr/bin/env python3
"""Validate the text-only Skill package limits and required entry documents."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re


MAX_FILES = 50
MAX_FILE_BYTES = 500 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
FORBIDDEN_SUFFIXES = {
    ".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".png",
    ".jpg", ".jpeg", ".gif", ".webp", ".zip", ".gz", ".tar", ".pyc", ".so",
}
SECRET_PATTERNS = {
    "playground_token": re.compile(r"\basp_[0-9A-Za-z]{20,}\b"),
    "openai_style_key": re.compile(r"\bsk-[0-9A-Za-z_-]{20,}\b"),
    "aws_access_key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    errors: list[str] = []
    warnings: list[str] = []
    files = [path for path in root.rglob("*") if path.is_file() or path.is_symlink()]
    if len(files) > MAX_FILES:
        errors.append(f"Too many files: {len(files)} > {MAX_FILES}")
    total = 0
    for path in files:
        relative = path.relative_to(root)
        if path.is_symlink():
            errors.append(f"Symlink forbidden: {relative}")
            continue
        size = path.stat().st_size
        total += size
        if size > MAX_FILE_BYTES:
            errors.append(f"File exceeds 500KB: {relative} ({size} bytes)")
        if path.suffix.casefold() in FORBIDDEN_SUFFIXES:
            errors.append(f"Binary/document file forbidden: {relative}")
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"Not UTF-8 text: {relative}")
            continue
        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(text):
                errors.append(f"Potential {label} in {relative}")
        if any(part == "__pycache__" for part in relative.parts):
            errors.append(f"Cache file must be removed: {relative}")
    if total > MAX_TOTAL_BYTES:
        errors.append(f"Total size exceeds 2MB: {total} bytes")
    skill = root / "SKILL.md"
    if not skill.is_file():
        errors.append("Missing SKILL.md")
    else:
        try:
            text = skill.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = ""
        match = re.match(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", text, re.S) if text else None
        if not match:
            if text:
                errors.append("SKILL.md has no valid YAML frontmatter delimiters")
        else:
            metadata: dict[str, str] = {}
            for line in match.group(1).splitlines():
                if ":" in line and not line.startswith((" ", "\t", "#")):
                    key, value = line.split(":", 1)
                    metadata[key.strip()] = value.strip().strip("'\"")
            name = metadata.get("name", "")
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name):
                errors.append("Frontmatter name must be a lowercase hyphenated identifier")
            if not metadata.get("description"):
                errors.append("Frontmatter description is missing or empty")
    for name in ("SUBMISSION.md", "README.md"):
        if not (root / name).is_file():
            errors.append(f"Missing {name}")
    if not (root / "GITHUB_URL.txt").is_file():
        warnings.append("GITHUB_URL.txt absent; the optional public-GitHub bonus is not claimed")
    print(
        json.dumps(
            {
                "valid": not errors,
                "root": str(root),
                "file_count": len(files),
                "total_bytes": total,
                "errors": errors,
                "warnings": warnings,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
