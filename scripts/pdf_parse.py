#!/usr/bin/env python3
"""Parse a scientific PDF into traceable text, layout and structure artifacts.

Core dependencies: Python 3.9+ and Poppler (pdfinfo, pdftotext, pdftoppm).
Optional: Tesseract 4+ for pages without a usable text layer. No third-party
Python package is required. Runtime artifacts may include rendered PNG pages;
the Skill submission itself is text-only.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Optional

# Allow invocation by absolute path without installing a package.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from layout import (  # noqa: E402
    Line,
    Word,
    apply_section_paths,
    classify_lines,
    extract_formula_candidates,
    extract_table_candidates,
    make_reading_markdown,
    mark_running_lines,
    order_page_lines,
    parse_bbox_xhtml,
)

VERSION = "1.0.0"


class ToolError(RuntimeError):
    pass


def run_command(command: list[str], timeout: int, log: list[dict[str, Any]], binary: bool = False) -> Any:
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise ToolError(f"Required executable not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        log.append({"command": command[:2], "status": "timeout", "timeout_s": timeout})
        raise ToolError(f"Command timed out after {timeout}s: {command[0]}") from exc
    entry = {
        "command": command[:2] + (["…"] if len(command) > 2 else []),
        "exit_code": completed.returncode,
        "elapsed_s": round(time.monotonic() - started, 3),
    }
    log.append(entry)
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip()
        raise ToolError(f"{Path(command[0]).name} exited {completed.returncode}: {message[:1500]}")
    return completed.stdout if binary else completed.stdout.decode("utf-8", errors="replace")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def pdf_info(path: Path, timeout: int, log: list[dict[str, Any]]) -> dict[str, Any]:
    raw = run_command(["pdfinfo", str(path)], timeout, log)
    result: dict[str, Any] = {}
    for line in raw.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            result[key.strip()] = value.strip()
    return result


def tool_version(executable: str) -> Optional[str]:
    if not shutil.which(executable):
        return None
    try:
        completed = subprocess.run(
            [executable, "-v"] if executable.startswith("pdf") else [executable, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=8,
            check=False,
        )
        first = completed.stdout.decode("utf-8", errors="replace").splitlines()
        return first[0].strip() if first else "version unavailable"
    except (OSError, subprocess.TimeoutExpired):
        return "version unavailable"


def parse_page_range(value: str, page_count: int) -> set[int]:
    pages: set[int] = set()
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_text, end_text = part.split("-", 1)
            start, end = int(start_text), int(end_text)
        else:
            start = end = int(part)
        if start < 1 or end < start or end > page_count:
            raise ValueError(f"Invalid 1-based page range: {part}; document has {page_count} pages")
        pages.update(range(start, end + 1))
    return pages


def needs_ocr(page: dict[str, Any]) -> bool:
    text = " ".join(line.text for line in page["lines"]).strip()
    word_count = sum(len(line.words) for line in page["lines"])
    alphanumeric = sum(char.isalnum() for char in text)
    return word_count < 12 or alphanumeric < 40


def available_tesseract_languages(executable: str) -> list[str]:
    try:
        completed = subprocess.run(
            [executable, "--list-langs"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    lines = completed.stdout.decode("utf-8", errors="replace").splitlines()
    return [line.strip() for line in lines[1:] if line.strip() and not line.startswith("List ")]


def choose_ocr_languages(requested: str, installed: list[str]) -> tuple[str, list[str]]:
    languages = [part.strip() for part in requested.split("+") if part.strip()]
    if not installed:
        return "+".join(languages), ["Could not enumerate Tesseract languages; requested value will be tried."]
    missing = [lang for lang in languages if lang not in installed]
    if not missing:
        return "+".join(languages), []
    fallback = [lang for lang in languages if lang in installed]
    if not fallback:
        fallback = ["eng"] if "eng" in installed else installed[:1]
    warnings = [
        f"OCR language(s) unavailable: {', '.join(missing)}; using {', '.join(fallback) or 'none'}."
    ]
    return "+".join(fallback), warnings


def ocr_page(
    page_number: int,
    image_path: Path,
    language: str,
    psm: int,
    dpi: int,
    timeout: int,
    log: list[dict[str, Any]],
) -> list[Line]:
    command = [
        "tesseract",
        str(image_path),
        "stdout",
        "-l",
        language,
        "--psm",
        str(psm),
        "tsv",
    ]
    raw = run_command(command, timeout, log)
    reader = csv.DictReader(io.StringIO(raw), delimiter="\t")
    grouped: dict[tuple[str, str, str, str], list[Word]] = {}
    for row in reader:
        if row.get("level") != "5" or not (row.get("text") or "").strip():
            continue
        try:
            left, top = float(row["left"]), float(row["top"])
            width, height = float(row["width"]), float(row["height"])
            confidence = float(row.get("conf", -1))
        except (KeyError, TypeError, ValueError):
            continue
        scale = 72.0 / dpi
        key = (
            row.get("page_num", "1"),
            row.get("block_num", "0"),
            row.get("par_num", "0"),
            row.get("line_num", "0"),
        )
        grouped.setdefault(key, []).append(
            Word(
                text=row["text"],
                x0=left * scale,
                y0=top * scale,
                x1=(left + width) * scale,
                y1=(top + height) * scale,
                confidence=confidence,
            )
        )
    lines: list[Line] = []
    for key, words in sorted(grouped.items(), key=lambda item: item[0]):
        words.sort(key=lambda word: (word.x0, word.y0))
        lines.append(
            Line(
                words=words,
                source_block="ocr_" + "_".join(key[:-1]),
                source_flow="ocr",
                method="tesseract_ocr",
            )
        )
    return lines


def render_page(
    pdf: Path,
    page_number: int,
    prefix: Path,
    dpi: int,
    timeout: int,
    log: list[dict[str, Any]],
) -> Path:
    prefix.parent.mkdir(parents=True, exist_ok=True)
    run_command(
        [
            "pdftoppm",
            "-f",
            str(page_number),
            "-l",
            str(page_number),
            "-r",
            str(dpi),
            "-png",
            "-singlefile",
            str(pdf),
            str(prefix),
        ],
        timeout,
        log,
    )
    path = prefix.with_suffix(".png")
    if not path.exists():
        raise ToolError(f"pdftoppm reported success but did not create {path.name}")
    return path


def safe_pdf_check(path: Path) -> None:
    if not path.is_file():
        raise ToolError(f"Input is not a file: {path}")
    with path.open("rb") as handle:
        prefix = handle.read(1024)
    if b"%PDF-" not in prefix:
        raise ToolError("Input does not contain a PDF header in its first 1024 bytes")


def serialize_original_text_layers(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Persist pre-OCR text layers under a separate, stable ID namespace."""
    rows: list[dict[str, Any]] = []
    for page in pages:
        originals = page.get("text_layer_lines", [])
        for index, line in enumerate(originals):
            line.reading_index = index
            line.line_id = f"p{page['pdf_page']:04d}_text_l{index:04d}"
            row = line.as_dict(page["pdf_page"])
            row["reading_index_basis"] = "original_producer_order"
            rows.append(row)
    return rows


def serialize_pages(pages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    page_rows: list[dict[str, Any]] = []
    line_rows: list[dict[str, Any]] = []
    block_rows: list[dict[str, Any]] = []
    for page in pages:
        ordered = sorted(page["lines"], key=lambda line: line.reading_index)
        current_lines = [line.as_dict(page["pdf_page"]) for line in ordered]
        line_rows.extend(current_lines)
        block_rows.extend(page.get("blocks", []))
        page_rows.append(
            {
                "pdf_page": page["pdf_page"],
                "width_pt": round(page["width"], 3),
                "height_pt": round(page["height"], 3),
                "coordinate_origin": "top_left",
                "extraction_method": page["extraction_method"],
                "ocr_applied": page.get("ocr_applied", False),
                "ocr_language": page.get("ocr_language"),
                "ocr_psm": page.get("ocr_psm"),
                "rendered_image": page.get("rendered_image"),
                "line_ids": [line.line_id for line in ordered],
                "text_layer_line_ids": [line.line_id for line in page.get("text_layer_lines", [])],
                "text_layer_line_count": len(page.get("text_layer_lines", [])),
                "block_ids": [block["block_id"] for block in page.get("blocks", [])],
                "word_count": sum(len(line.words) for line in ordered),
                "low_confidence_ocr_words": [
                    {"line_id": line.line_id, "text": word.text, "confidence": word.confidence}
                    for line in ordered
                    for word in line.words
                    if word.confidence is not None and word.confidence < 60
                ],
            }
        )
    return page_rows, line_rows, block_rows


def parse_pdf(args: argparse.Namespace) -> dict[str, Any]:
    started = time.monotonic()
    pdf = args.pdf.resolve()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    log: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    safe_pdf_check(pdf)
    source = {
        "file_name": pdf.name,
        "sha256": sha256_file(pdf),
        "size_bytes": pdf.stat().st_size,
    }
    # Save an honest early record before expensive operations.
    early = {
        "schema_version": VERSION,
        "status": "partial",
        "source": source,
        "issues": [{"code": "processing", "message": "Parsing has started but is not complete."}],
    }
    write_json(out / "parse.json", early)

    info = pdf_info(pdf, args.timeout, log)
    if str(info.get("Encrypted", "no")).lower().startswith("yes"):
        raise ToolError("PDF is encrypted; supply a legitimately decrypted copy rather than bypassing access controls")
    try:
        page_count = int(info.get("Pages", "0"))
    except ValueError as exc:
        raise ToolError("pdfinfo returned an invalid page count") from exc
    if page_count < 1:
        raise ToolError("PDF contains no readable pages")

    bbox_payload = run_command(
        ["pdftotext", "-bbox-layout", str(pdf), "-"], args.timeout, log, binary=True
    )
    pages = parse_bbox_xhtml(bbox_payload)
    if len(pages) != page_count:
        raise ToolError(
            f"Page mapping is unsafe: pdfinfo reports {page_count} pages but bbox extraction returned {len(pages)}; "
            "no content will be assigned by guessed page indices"
        )
    if [page["pdf_page"] for page in pages] != list(range(1, page_count + 1)):
        raise ToolError("BBox extraction did not establish a unique, contiguous 1-based page mapping")

    selected_render = parse_page_range(args.render_pages, page_count) if args.render_pages else set()
    if args.ocr == "all":
        ocr_pages = set(range(1, page_count + 1))
    elif args.ocr == "none":
        ocr_pages = set()
    else:
        ocr_pages = {page["pdf_page"] for page in pages if needs_ocr(page)}
    ocr_pages -= set(int(p) for p in args.skip_ocr_pages) if args.skip_ocr_pages else set()

    tesseract = shutil.which("tesseract")
    language = args.ocr_lang
    if ocr_pages and not tesseract:
        issues.append(
            {
                "code": "ocr_unavailable",
                "pdf_pages": sorted(ocr_pages),
                "message": "Pages need OCR or were explicitly requested for OCR, but tesseract is not installed. Rendered pages are retained for manual transcription.",
            }
        )
        selected_render |= ocr_pages
        ocr_pages = set()
    elif ocr_pages and tesseract:
        installed = available_tesseract_languages(tesseract)
        language, language_warnings = choose_ocr_languages(language, installed)
        for warning in language_warnings:
            issues.append({"code": "ocr_language", "message": warning})
        if not language:
            issues.append({"code": "ocr_language", "message": "No OCR language is available."})
            selected_render |= ocr_pages
            ocr_pages = set()

    for page_number in sorted(ocr_pages | selected_render):
        prefix = out / "pages" / f"page-{page_number:04d}"
        try:
            image = render_page(pdf, page_number, prefix, args.dpi, args.timeout, log)
            if page_number <= len(pages):
                pages[page_number - 1]["rendered_image"] = str(image.relative_to(out))
        except (ToolError, OSError) as exc:
            issues.append({"code": "render_failed", "pdf_page": page_number, "message": str(exc)})
            if page_number in ocr_pages:
                ocr_pages.remove(page_number)
            continue
        if page_number in ocr_pages and page_number <= len(pages):
            try:
                ocr_lines = ocr_page(
                    page_number,
                    image,
                    language,
                    args.ocr_psm,
                    args.dpi,
                    args.timeout,
                    log,
                )
                if not ocr_lines:
                    raise ToolError("Tesseract returned no positioned words")
                page = pages[page_number - 1]
                page["text_layer_lines"] = page["lines"]
                page["lines"] = ocr_lines
                page["ocr_applied"] = True
                page["ocr_language"] = language
                page["ocr_psm"] = args.ocr_psm
                page["extraction_method"] = "tesseract_ocr_with_rendered_page"
            except (ToolError, OSError, csv.Error, ValueError) as exc:
                issues.append({"code": "ocr_failed", "pdf_page": page_number, "message": str(exc)})

    for page in pages:
        order_page_lines(page)
    running = mark_running_lines(pages)
    # Running-line detection must precede final reading order. Re-run ordering
    # after labels change, then classify and build traceable blocks.
    for page in pages:
        order_page_lines(page)
    classify_lines(pages)
    outline = apply_section_paths(pages)
    formulas = extract_formula_candidates(pages)
    tables = extract_table_candidates(pages)
    original_text_layer_rows = serialize_original_text_layers(pages)
    page_rows, line_rows, block_rows = serialize_pages(pages)

    for page in pages:
        if needs_ocr(page):
            issues.append(
                {
                    "code": "sparse_or_unreadable_text",
                    "pdf_page": page["pdf_page"],
                    "extraction_method": page["extraction_method"],
                    "message": "The selected reading layer is still sparse; inspect the rendered page and transcribe only legible content.",
                }
            )
        low_confidence = [
            word
            for line in page["lines"]
            for word in line.words
            if word.confidence is not None and word.confidence < 60
        ]
        if low_confidence:
            issues.append(
                {
                    "code": "low_confidence_ocr",
                    "pdf_page": page["pdf_page"],
                    "word_count": len(low_confidence),
                    "message": "Low-confidence OCR words are indexed by page; verify answer-relevant words against the rendered source.",
                }
            )
        for line in page["lines"]:
            if "\ufffd" in line.text or "\x00" in line.text:
                issues.append(
                    {
                        "code": "unicode_replacement_or_nul",
                        "pdf_page": page["pdf_page"],
                        "line_id": line.line_id,
                        "message": "Replacement/NUL characters were preserved; verify against the rendered source.",
                    }
                )

    methods = sorted(
        {line.method for page in pages for line in page["lines"]}
        | {row["extraction"]["method"] for row in original_text_layer_rows}
    )
    # Any recorded extraction issue prevents an unqualified success. Agents may
    # still complete a verified case answer after resolving the relevant issue.
    status = "partial" if issues else "success"
    result = {
        "schema_version": VERSION,
        "status": status,
        "source": source,
        "coordinate_system": {
            "units": "PDF points (OCR pixels converted at 72/dpi)",
            "origin": "top-left",
            "bbox_order": ["x0", "y0", "x1", "y1"],
            "pdf_page_base": 1,
        },
        "document": {
            "page_count": page_count,
            "metadata_from_pdfinfo": info,
            "outline": outline,
            "running_line_keys_normalized": running,
        },
        "pages": page_rows,
        "statistics": {
            "lines": len(line_rows),
            "preserved_text_layer_lines": len(original_text_layer_rows),
            "blocks": len(block_rows),
            "words": sum(page["word_count"] for page in page_rows),
            "table_candidates": len(tables),
            "formula_candidates": len(formulas),
            "ocr_pages": sorted(page["pdf_page"] for page in pages if page.get("ocr_applied")),
        },
        "extraction": {
            "methods": methods,
            "parser_version": VERSION,
            "tool_versions": {
                name: tool_version(name) for name in ["pdfinfo", "pdftotext", "pdftoppm", "tesseract"]
            },
            "ocr_requested": args.ocr,
            "ocr_language_requested": args.ocr_lang,
            "ocr_language_used": language if any(p.get("ocr_applied") for p in pages) else None,
            "commands": log,
        },
        "issues": issues,
        "uncertainty": [
            "Header/footer, title, formula and table labels are heuristic candidates unless independently verified.",
            "Raw source tokens are retained; whitespace joining is a reading view and not a claim about glyph-level spacing.",
            "Cross-page paragraph/table merging and mathematical LaTeX reconstruction are intentionally not inferred automatically.",
        ],
        "artifacts": {
            "lines": "lines.jsonl",
            "pre_ocr_text_layers": "text-layer-lines.jsonl",
            "blocks": "blocks.jsonl",
            "reading_view": "document.md",
            "table_candidates": "tables.json",
            "formula_candidates": "formulas.json",
            "run_log": "run.log",
        },
        "elapsed_s": round(time.monotonic() - started, 3),
    }
    write_jsonl(out / "lines.jsonl", line_rows)
    write_jsonl(out / "text-layer-lines.jsonl", original_text_layer_rows)
    write_jsonl(out / "blocks.jsonl", block_rows)
    (out / "document.md").write_text(make_reading_markdown(pdf.name, pages), encoding="utf-8")
    write_json(out / "tables.json", {"status": "candidates_only", "tables": tables})
    write_json(out / "formulas.json", {"status": "candidates_only", "formulas": formulas})
    (out / "run.log").write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False) for entry in log) + "\n",
        encoding="utf-8",
    )
    write_json(out / "parse.json", result)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", required=True, type=Path, help="Actual input PDF")
    parser.add_argument("--out", required=True, type=Path, help="Artifact directory (may contain runtime PNGs)")
    parser.add_argument("--ocr", choices=["auto", "all", "none"], default="auto")
    parser.add_argument("--ocr-lang", default="eng", help="Tesseract language(s), e.g. eng or eng+chi_sim")
    parser.add_argument("--ocr-psm", type=int, default=3, help="Tesseract page segmentation mode (default: 3)")
    parser.add_argument("--skip-ocr-pages", type=int, nargs="+", default=[], help="1-based pages to leave on text layer")
    parser.add_argument("--dpi", type=int, default=300, help="Rendering/OCR resolution (default: 300)")
    parser.add_argument("--render-pages", default="", help="Additional pages/ranges to render, e.g. 1,3-5")
    parser.add_argument("--timeout", type=int, default=90, help="Per external command timeout in seconds")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        result = parse_pdf(args)
    except Exception as exc:
        # Fatal failures must be inspectable even when the cause is outside
        # the expected Poppler/OCR error set. Do not catch KeyboardInterrupt.
        failure = {
            "schema_version": VERSION,
            "status": "unavailable",
            "source": {"file_name": str(args.pdf)},
            "issues": [
                {
                    "code": "fatal_parse_error",
                    "exception_type": type(exc).__name__,
                    "message": str(exc),
                }
            ],
            "uncertainty": ["No complete, reliably page-mapped document result was established."],
        }
        try:
            out = args.out.resolve()
            out.mkdir(parents=True, exist_ok=True)
            write_json(out / "parse.json", failure)
        except Exception as write_exc:
            failure["issues"].append(
                {
                    "code": "failure_record_write_failed",
                    "exception_type": type(write_exc).__name__,
                    "message": str(write_exc),
                }
            )
        print(json.dumps(failure, ensure_ascii=False))
        return 1
    print(
        json.dumps(
            {
                "status": result["status"],
                "out": str(args.out.resolve()),
                "pages": result["document"]["page_count"],
                "issues": len(result["issues"]),
                "elapsed_s": result["elapsed_s"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
