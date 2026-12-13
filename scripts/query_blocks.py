#!/usr/bin/env python3
"""Retrieve small, source-located excerpts from pdf_parse.py artifacts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from typing import Any


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Invalid JSONL at {path}:{number}: {exc}") from exc
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="Directory containing parse.json/blocks.jsonl")
    parser.add_argument("--page", type=int, action="append", help="1-based PDF page; repeatable")
    parser.add_argument("--pattern", help="Case-insensitive regex over block text")
    parser.add_argument("--section", help="Case-insensitive substring in section_path")
    parser.add_argument("--block-id", action="append", help="Exact block id; repeatable")
    parser.add_argument("--role", action="append", help="Exact role; repeatable")
    parser.add_argument("--context", type=int, default=0, help="Adjacent blocks to include per page")
    parser.add_argument("--limit", type=int, default=40, help="Maximum primary matches (default: 40)")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of compact text")
    args = parser.parse_args()
    blocks = load_jsonl(args.root / "blocks.jsonl")
    selected: list[dict[str, Any]] = []
    regex = re.compile(args.pattern, re.I) if args.pattern else None
    for block in blocks:
        if args.page and block.get("pdf_page") not in args.page:
            continue
        if args.block_id and block.get("block_id") not in args.block_id:
            continue
        if args.role and block.get("role") not in args.role:
            continue
        if regex and not regex.search(block.get("text", "")):
            continue
        if args.section and not any(args.section.casefold() in str(part).casefold() for part in block.get("section_path", [])):
            continue
        selected.append(block)
        if len(selected) >= args.limit:
            break
    if args.context > 0 and selected:
        wanted = set()
        for match in selected:
            page_blocks = [b for b in blocks if b.get("pdf_page") == match.get("pdf_page")]
            try:
                index = page_blocks.index(match)
            except ValueError:
                continue
            for nearby in page_blocks[max(0, index - args.context): index + args.context + 1]:
                wanted.add(nearby["block_id"])
        selected = [block for block in blocks if block.get("block_id") in wanted]
    if args.json:
        print(json.dumps({"count": len(selected), "blocks": selected}, ensure_ascii=False, indent=2))
    else:
        for block in selected:
            location = f"p.{block['pdf_page']} {block['block_id']} {block['role']} bbox={block['bbox']}"
            section = " > ".join(block.get("section_path", [])) or "(no section assigned)"
            print(f"\n[{location}]\n[section: {section}]\n{block['text']}")
        if not selected:
            print("No matching blocks. This is a search result, not evidence that the material is unreported.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
