#!/usr/bin/env python3
"""Coordinate-based, standard-library layout primitives for scientific PDFs.

The module never discards source text. Running headers/footers, formulas and
layout-derived tables are labels or candidates, not silently accepted facts.
"""
from __future__ import annotations

import math
import re
import statistics
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional


@dataclass
class Word:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    confidence: Optional[float] = None

    def as_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "text": self.text,
            "bbox": bbox_list(self),
        }
        if self.confidence is not None:
            value["confidence"] = round(self.confidence, 3)
        return value


@dataclass(eq=False)
class Line:
    words: list[Word]
    source_block: str
    source_flow: str = "0"
    method: str = "text_layer"
    role: str = "body"
    column: str = "span"
    reading_index: int = -1
    line_id: str = ""
    section_path: list[str] = field(default_factory=list)
    source_line_ids: list[str] = field(default_factory=list)

    @property
    def x0(self) -> float:
        return min(w.x0 for w in self.words)

    @property
    def y0(self) -> float:
        return min(w.y0 for w in self.words)

    @property
    def x1(self) -> float:
        return max(w.x1 for w in self.words)

    @property
    def y1(self) -> float:
        return max(w.y1 for w in self.words)

    @property
    def height(self) -> float:
        return max(0.01, self.y1 - self.y0)

    @property
    def text(self) -> str:
        return join_words(self.words)

    def as_dict(self, page_number: int) -> dict[str, Any]:
        return {
            "line_id": self.line_id,
            "pdf_page": page_number,
            "bbox": bbox_list(self),
            "text": self.text,
            "raw_words": [w.as_dict() for w in self.words],
            "role": self.role,
            "column": self.column,
            "reading_index": self.reading_index,
            "section_path": self.section_path,
            "extraction": {
                "method": self.method,
                "source_flow": self.source_flow,
                "source_block": self.source_block,
            },
        }


CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
NO_SPACE_BEFORE = set(",.;:!?%)]}，。；：！？、）】》")
NO_SPACE_AFTER = set("([{（【《")
CAPTION_RE = re.compile(
    r"^\s*(?P<kind>Figure|Fig\.?|TABLE|Table|FIGURE|图|表)\s*"
    r"(?P<label>[A-Za-z]?\d+[A-Za-z]?(?:[.-]\d+)*|[IVXLCDM]+)?\b\s*[:.．-]?",
    re.IGNORECASE,
)
HEADING_RE = re.compile(
    r"^\s*(?:(?P<number>\d+(?:\.\d+){0,5})[.)]?\s+|"
    r"(?P<plain>Abstract|Introduction|Background|Methods?|Methodology|"
    r"Results?(?:\s+and\s+Discussion)?|Discussion|Conclusions?|"
    r"Acknowledg(?:e)?ments?|References|Bibliography|Appendix(?:\s+[A-Z0-9]+)?|"
    r"Supporting Information|Supplementary (?:Materials|Information)|"
    r"摘要|引言|方法|结果|讨论|结论|参考文献|附录)\b|"
    r"(?P<chinese>第[一二三四五六七八九十百千万\d]+[章节]\s+))",
    re.IGNORECASE,
)
EQUATION_NUMBER_RE = re.compile(r"\s*[\(（]([A-Za-z]?\d+(?:[.-]\d+)*[A-Za-z]?)[\)）]\s*$")
MATH_CHARS = set("=±∓×÷⋅≤≥≈≠≡∑∏∫∮√∞∂∇∈∉⊂⊃⊆⊇→←↔⇒⇔λμνπρστφχψωαβγδεζηθικξοϵ")
FOOTNOTE_RE = re.compile(r"^\s*(?:[*†‡§¶#]|\d+[.)]|[a-z][.)])\s+")


def bbox_list(item: Any) -> list[float]:
    return [round(item.x0, 3), round(item.y0, 3), round(item.x1, 3), round(item.y1, 3)]


def union_bbox(items: Iterable[Any]) -> list[float]:
    values = list(items)
    if not values:
        return [0.0, 0.0, 0.0, 0.0]
    return [
        round(min(v.x0 for v in values), 3),
        round(min(v.y0 for v in values), 3),
        round(max(v.x1 for v in values), 3),
        round(max(v.y1 for v in values), 3),
    ]


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(node: ET.Element, name: str) -> Iterable[ET.Element]:
    return (child for child in node.iter() if _local_name(child.tag) == name)


def _float(node: ET.Element, key: str, default: float = 0.0) -> float:
    try:
        return float(node.attrib.get(key, default))
    except (TypeError, ValueError):
        return default


def join_words(words: list[Word]) -> str:
    """Join extractor words without changing their Unicode characters.

    Raw word tokens and boxes are always retained. Spacing is only a reading
    view: CJK-adjacent tokens and punctuation do not receive artificial spaces.
    """
    if not words:
        return ""
    pieces = [words[0].text]
    for previous, current in zip(words, words[1:]):
        left = pieces[-1][-1:] if pieces[-1] else ""
        right = current.text[:1]
        no_space = (
            right in NO_SPACE_BEFORE
            or left in NO_SPACE_AFTER
            or (CJK_RE.match(left or "") and CJK_RE.match(right or ""))
            or (left == "-" and right.isalnum())
        )
        pieces.append(("" if no_space else " ") + current.text)
    return "".join(pieces)


def parse_bbox_xhtml(payload: bytes | str) -> list[dict[str, Any]]:
    """Parse `pdftotext -bbox-layout` XHTML into pages of positioned lines."""
    root = ET.fromstring(payload)
    pages: list[dict[str, Any]] = []
    for page_index, page_node in enumerate(_children(root, "page"), start=1):
        width = _float(page_node, "width")
        height = _float(page_node, "height")
        lines: list[Line] = []
        consumed_line_nodes: set[int] = set()
        for flow_index, flow in enumerate(
            [n for n in page_node if _local_name(n.tag) == "flow"]
        ):
            blocks = [n for n in flow if _local_name(n.tag) == "block"]
            for block_index, block in enumerate(blocks):
                block_name = f"f{flow_index}b{block_index}"
                for line_node in [n for n in block if _local_name(n.tag) == "line"]:
                    consumed_line_nodes.add(id(line_node))
                    words = [
                        Word(
                            text="".join(word_node.itertext()),
                            x0=_float(word_node, "xMin"),
                            y0=_float(word_node, "yMin"),
                            x1=_float(word_node, "xMax"),
                            y1=_float(word_node, "yMax"),
                        )
                        for word_node in line_node
                        if _local_name(word_node.tag) == "word"
                    ]
                    words = [w for w in words if w.text != ""]
                    if words:
                        lines.append(
                            Line(
                                words=words,
                                source_block=block_name,
                                source_flow=str(flow_index),
                            )
                        )
        # Some producers mix wrapped and unwrapped lines. Recover every XML
        # line node not consumed above, rather than only all-or-nothing pages.
        for line_index, line_node in enumerate(_children(page_node, "line")):
            if id(line_node) in consumed_line_nodes:
                continue
            words = [
                Word(
                    text="".join(word_node.itertext()),
                    x0=_float(word_node, "xMin"),
                    y0=_float(word_node, "yMin"),
                    x1=_float(word_node, "xMax"),
                    y1=_float(word_node, "yMax"),
                )
                for word_node in line_node
                if _local_name(word_node.tag) == "word"
            ]
            words = [w for w in words if w.text != ""]
            if words:
                lines.append(Line(words=words, source_block=f"recovered{line_index}"))
        pages.append(
            {
                "pdf_page": page_index,
                "width": width,
                "height": height,
                "lines": lines,
                "extraction_method": "pdftotext_bbox_layout",
            }
        )
    return pages


def _running_key(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).casefold()
    value = re.sub(r"\d+", "#", value)
    value = re.sub(r"[^\w#]+", "", value, flags=re.UNICODE)
    return value


def mark_running_lines(pages: list[dict[str, Any]]) -> list[str]:
    """Mark repeated edge lines; source lines remain available in all outputs."""
    occurrences: dict[str, list[tuple[int, Line, str]]] = {}
    for page in pages:
        height = page["height"] or 1.0
        for line in page["lines"]:
            y = (line.y0 + line.y1) / 2 / height
            edge = "header_candidate" if y < 0.105 else "footer_candidate" if y > 0.90 else ""
            if not edge:
                continue
            key = _running_key(line.text)
            if len(key) >= 3:
                occurrences.setdefault(key, []).append((page["pdf_page"], line, edge))
    count = len(pages)
    minimum = 2 if 1 < count <= 3 else max(3, math.ceil(count * 0.5))
    marked: list[str] = []
    for key, values in occurrences.items():
        distinct_pages = {p for p, _, _ in values}
        kinds = {kind for _, _, kind in values}
        if len(distinct_pages) >= minimum and len(kinds) == 1:
            kind = kinds.pop()
            for _, line, _ in values:
                line.role = kind
            marked.append(key)
    return sorted(marked)


def _is_spanning(line: Line, width: float) -> bool:
    if width <= 0:
        return True
    span = line.x1 - line.x0
    crosses_center = line.x0 < 0.45 * width and line.x1 > 0.55 * width
    return span > 0.70 * width or (crosses_center and span > 0.28 * width)


def _vertical_gaps(lines: list[Line], width: float) -> list[tuple[float, float]]:
    if not lines or width <= 0:
        return []
    intervals = sorted((max(0.0, l.x0), min(width, l.x1)) for l in lines)
    merged: list[list[float]] = []
    for start, end in intervals:
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    gaps: list[tuple[float, float]] = []
    for left, right in zip(merged, merged[1:]):
        gap_start, gap_end = left[1], right[0]
        center = (gap_start + gap_end) / 2
        if (
            gap_end - gap_start >= max(10.0, 0.022 * width)
            and 0.12 * width <= center <= 0.88 * width
        ):
            gaps.append((gap_start, gap_end))
    return gaps


def order_column_segment(lines: list[Line], width: float, prefix: str = "c") -> list[Line]:
    """Recursively XY-cut a non-spanning segment into vertical columns."""
    if len(lines) <= 1:
        for line in lines:
            line.column = prefix
        return list(lines)
    candidates: list[tuple[float, float, list[Line], list[Line]]] = []
    for start, end in _vertical_gaps(lines, width):
        left = [l for l in lines if l.x1 <= start + 0.75]
        right = [l for l in lines if l.x0 >= end - 0.75]
        crossing = [l for l in lines if l not in left and l not in right]
        if crossing or not left or not right:
            continue
        if len(left) + len(right) != len(lines):
            continue
        if min(len(left), len(right)) < max(1, int(0.08 * len(lines))):
            continue
        center_penalty = abs((start + end) / 2 - width / 2) / max(width, 1)
        score = (end - start) / max(width, 1) - 0.08 * center_penalty
        candidates.append((score, start, left, right))
    if not candidates:
        for line in sorted(lines, key=lambda l: (l.y0, l.x0)):
            line.column = prefix
        return sorted(lines, key=lambda l: (l.y0, l.x0))
    _, _, left, right = max(candidates, key=lambda item: item[0])
    return order_column_segment(left, width, prefix + "L") + order_column_segment(
        right, width, prefix + "R"
    )


def order_page_lines(page: dict[str, Any]) -> list[Line]:
    """Order spanning elements by y, and intervening text column by column."""
    width = page["width"]
    candidates = [
        l
        for l in page["lines"]
        if l.role not in {"header_candidate", "footer_candidate"}
    ]
    candidates.sort(key=lambda l: ((l.y0 + l.y1) / 2, l.x0))
    ordered: list[Line] = []
    segment: list[Line] = []

    def flush() -> None:
        nonlocal segment
        if segment:
            ordered.extend(order_column_segment(segment, width))
            segment = []

    for line in candidates:
        if _is_spanning(line, width):
            flush()
            line.column = "span"
            ordered.append(line)
        else:
            segment.append(line)
    flush()
    # Running lines are appended to the traceable line list, not merged into
    # the body reading view and not deleted.
    running = [l for l in page["lines"] if l not in ordered]
    running.sort(key=lambda l: (l.y0, l.x0))
    for line in running:
        line.column = "edge"
    final = ordered + running
    for index, line in enumerate(final):
        line.reading_index = index
        line.line_id = f"p{page['pdf_page']:04d}_l{index:04d}"
    return final


def _median_line_height(pages: list[dict[str, Any]]) -> float:
    heights = [line.height for page in pages for line in page["lines"] if line.words]
    return statistics.median(heights) if heights else 10.0


def classify_lines(pages: list[dict[str, Any]]) -> None:
    median_height = _median_line_height(pages)
    for page in pages:
        for line in page["lines"]:
            if line.role in {"header_candidate", "footer_candidate"}:
                continue
            text = line.text.strip()
            caption = CAPTION_RE.match(text)
            heading = HEADING_RE.match(text)
            if caption and caption.group("kind"):
                kind = caption.group("kind").casefold()
                line.role = "table_caption" if kind.startswith("tab") or kind == "表" else "figure_caption"
            elif (
                heading
                and len(text) <= 180
                and len(line.words) <= 35
                and (
                    not heading.group("number")
                    or re.search(r"[A-Za-z\u3400-\u4dbf\u4e00-\u9fff]", text[heading.end():])
                )
            ):
                line.role = "heading"
            elif _looks_like_equation(line):
                line.role = "formula_candidate"
            elif (
                line.y0 > 0.82 * page["height"]
                and line.height < 0.90 * median_height
                and FOOTNOTE_RE.match(text)
            ):
                line.role = "footnote_candidate"
        # Largest short lines above the first major section are title candidates.
        body = [l for l in page["lines"] if not l.role.endswith("_candidate")]
        if page["pdf_page"] == 1 and body:
            maximum = max(l.height for l in body)
            for line in body:
                if (
                    line.y0 < 0.36 * page["height"]
                    and line.height >= max(1.18 * median_height, 0.88 * maximum)
                    and 3 <= len(line.text.strip()) <= 300
                    and line.role == "body"
                ):
                    line.role = "title_candidate"


def _looks_like_equation(line: Line) -> bool:
    text = line.text.strip()
    if len(text) < 2 or len(text) > 450:
        return False
    math_count = sum(char in MATH_CHARS for char in text)
    numbered = bool(EQUATION_NUMBER_RE.search(text))
    operator_heavy = math_count >= 2 and math_count / max(len(text), 1) > 0.025
    return numbered and (math_count >= 1 or len(line.words) < 35) or operator_heavy


def _heading_level(text: str) -> int:
    match = HEADING_RE.match(text.strip())
    if match and match.group("number"):
        return min(8, match.group("number").count(".") + 1)
    appendix = re.match(r"^\s*Appendix\s+([A-Z0-9]+)", text, re.I)
    if appendix and len(appendix.group(1)) > 1 and "." in appendix.group(1):
        return min(8, appendix.group(1).count(".") + 1)
    return 1


def build_blocks(page: dict[str, Any]) -> list[dict[str, Any]]:
    """Group consecutive lines from the same producer block and layout column."""
    blocks: list[dict[str, Any]] = []
    current: list[Line] = []

    def compatible(line: Line) -> bool:
        if not current:
            return True
        previous = current[-1]
        if line.source_block != previous.source_block or line.column != previous.column:
            return False
        atomic = {
            "heading",
            "title_candidate",
            "table_caption",
            "figure_caption",
            "formula_candidate",
            "header_candidate",
            "footer_candidate",
            "footnote_candidate",
        }
        if line.role in atomic or previous.role in atomic:
            return False
        if line.role != previous.role:
            return False
        gap = line.y0 - previous.y1
        if gap > max(12.0, 1.25 * max(line.height, previous.height)):
            return False
        return True

    def flush() -> None:
        nonlocal current
        if not current:
            return
        index = len(blocks)
        first = current[0]
        blocks.append(
            {
                "block_id": f"p{page['pdf_page']:04d}_b{index:04d}",
                "pdf_page": page["pdf_page"],
                "bbox": union_bbox(current),
                "line_ids": [line.line_id for line in current],
                "text": "\n".join(line.text for line in current),
                "role": first.role,
                "column": first.column,
                "section_path": first.section_path,
                "extraction_methods": sorted({line.method for line in current}),
                "source_blocks": sorted({line.source_block for line in current}),
            }
        )
        current = []

    for line in sorted(page["lines"], key=lambda l: l.reading_index):
        if not compatible(line):
            flush()
        current.append(line)
    flush()
    return blocks


def apply_section_paths(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    outline: list[dict[str, Any]] = []
    stack: list[tuple[int, str]] = []
    in_references = False
    for page in pages:
        for line in sorted(page["lines"], key=lambda l: l.reading_index):
            text = line.text.strip()
            if line.role == "heading":
                level = _heading_level(text)
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, text))
                outline.append(
                    {
                        "title": text,
                        "level": level,
                        "pdf_page": page["pdf_page"],
                        "line_id": line.line_id,
                        "bbox": bbox_list(line),
                    }
                )
                in_references = bool(re.match(r"^(References|Bibliography|参考文献)\b", text, re.I))
            elif line.role == "title_candidate":
                pass
            line.section_path = [title for _, title in stack]
            if in_references and line.role == "body" and text:
                line.role = "reference_entry"
        page["blocks"] = build_blocks(page)
    return outline


def extract_formula_candidates(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    formulas: list[dict[str, Any]] = []
    for page in pages:
        for line in page["lines"]:
            if line.role != "formula_candidate":
                continue
            match = EQUATION_NUMBER_RE.search(line.text)
            formulas.append(
                {
                    "formula_id": f"formula_p{page['pdf_page']:04d}_{len(formulas):04d}",
                    "pdf_page": page["pdf_page"],
                    "line_id": line.line_id,
                    "bbox": bbox_list(line),
                    "raw_unicode_text": line.text,
                    "equation_number": match.group(1) if match else None,
                    "status": "candidate_requires_visual_verification",
                    "latex": None,
                    "uncertainty": "Coordinates preserve source tokens; mathematical semantics and LaTeX are not inferred.",
                }
            )
    return formulas


def _split_table_cells(line: Line) -> list[dict[str, Any]]:
    if len(line.words) < 2:
        return []
    heights = [w.y1 - w.y0 for w in line.words]
    scale = statistics.median(heights) if heights else line.height
    gaps = [b.x0 - a.x1 for a, b in zip(line.words, line.words[1:])]
    positive = sorted(g for g in gaps if g > 0)
    # Column gaps must substantially exceed ordinary inter-word spacing. The
    # adaptive floor avoids splitting every numeric token into its own column.
    ordinary = statistics.median(positive) if positive else 0.0
    threshold = max(7.0, 0.85 * scale, min(18.0, 2.8 * ordinary))
    groups: list[list[Word]] = [[line.words[0]]]
    for word, gap in zip(line.words[1:], gaps):
        if gap >= threshold:
            groups.append([word])
        else:
            groups[-1].append(word)
    if len(groups) < 2:
        return []
    return [
        {"text": join_words(group), "bbox": union_bbox(group), "words": [w.as_dict() for w in group]}
        for group in groups
    ]


def _merge_visual_rows(lines: list[Line]) -> list[Line]:
    """Merge same-baseline physical lines, which often represent table cells."""
    clusters: list[list[Line]] = []
    for line in sorted(lines, key=lambda item: ((item.y0 + item.y1) / 2, item.x0)):
        center = (line.y0 + line.y1) / 2
        if clusters:
            previous = clusters[-1]
            previous_center = statistics.median((item.y0 + item.y1) / 2 for item in previous)
            tolerance = max(3.0, 0.60 * max(line.height, max(item.height for item in previous)))
            if abs(center - previous_center) <= tolerance:
                previous.append(line)
                continue
        clusters.append([line])
    merged_rows: list[Line] = []
    for cluster in clusters:
        words = sorted((word for item in cluster for word in item.words), key=lambda word: (word.x0, word.y0))
        source_ids = [item.line_id for item in cluster if item.line_id]
        merged_rows.append(
            Line(
                words=words,
                source_block="+".join(sorted({item.source_block for item in cluster})),
                source_flow="+".join(sorted({item.source_flow for item in cluster})),
                method="+".join(sorted({item.method for item in cluster})),
                line_id="+".join(source_ids),
                source_line_ids=source_ids,
            )
        )
    return merged_rows


def extract_table_candidates(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Find coordinate-supported text-table runs, retaining every cell box.

    This intentionally emits candidates. Ruling-free multirow/multicolumn and
    cross-page tables require visual verification or a dedicated table engine.
    """
    tables: list[dict[str, Any]] = []
    for page in pages:
        physical_body = [
            line
            for line in sorted(page["lines"], key=lambda l: (l.y0, l.x0))
            if line.role
            not in {
                "header_candidate",
                "footer_candidate",
                "heading",
                "title_candidate",
                "figure_caption",
                "table_caption",
                "formula_candidate",
            }
        ]
        body = _merge_visual_rows(physical_body)
        row_map = {id(line): _split_table_cells(line) for line in body}
        runs: list[list[Line]] = []
        run: list[Line] = []
        for line in body:
            cells = row_map[id(line)]
            if len(cells) >= 2:
                if run:
                    gap = line.y0 - run[-1].y1
                    if gap > max(24.0, 2.2 * max(line.height, run[-1].height)):
                        if len(run) >= 2:
                            runs.append(run)
                        run = []
                run.append(line)
            elif run:
                if len(run) >= 2:
                    runs.append(run)
                run = []
        if len(run) >= 2:
            runs.append(run)
        captions = [l for l in page["lines"] if l.role == "table_caption"]
        for rows in runs:
            if max(len(row_map[id(line)]) for line in rows) < 2:
                continue
            box = union_bbox(rows)
            nearest: Optional[Line] = None
            distance = float("inf")
            for caption in captions:
                vertical = min(abs(caption.y1 - box[1]), abs(box[3] - caption.y0))
                if vertical < distance and vertical < max(320.0, 0.45 * page["height"]):
                    nearest, distance = caption, vertical
            if nearest is None:
                # Without a caption, aligned columns of body prose are too
                # easily mistaken for a table. Keep such layout only in lines.
                continue
            row_values = [
                {
                    "row_index": index,
                    "line_id": line.line_id,
                    "source_line_ids": line.source_line_ids or ([line.line_id] if line.line_id else []),
                    "bbox": bbox_list(line),
                    "cells": row_map[id(line)],
                }
                for index, line in enumerate(rows)
            ]
            max_columns = max(len(row["cells"]) for row in row_values)
            matrix = [[cell["text"] for cell in row["cells"]] for row in row_values]
            matrix = [row + [""] * (max_columns - len(row)) for row in matrix]
            markdown = "\n".join("| " + " | ".join(row) + " |" for row in matrix)
            caption_text = nearest.text if nearest else None
            tables.append(
                {
                    "table_id": f"table_p{page['pdf_page']:04d}_{len(tables):04d}",
                    "pdf_page": page["pdf_page"],
                    "caption": caption_text,
                    "caption_line_id": nearest.line_id if nearest else None,
                    "caption_distance_pt": round(distance, 3),
                    "bbox": box,
                    "rows": row_values,
                    "markdown_unverified": markdown,
                    "status": "candidate_requires_visual_verification",
                    "uncertainty": (
                        "Variable cell counts and adjacent columns are preserved by coordinates; "
                        "column alignment, merged cells, header levels and continuation rows are not asserted."
                    ),
                }
            )
    # Keep every distinct run: separate runs may be genuine table fragments,
    # not duplicates. Rank by caption distance so the Agent checks the most
    # likely region first without losing other candidate rows.
    grouped: dict[str, list[dict[str, Any]]] = {}
    for table in tables:
        grouped.setdefault(table["caption_line_id"], []).append(table)
    ranked: list[dict[str, Any]] = []
    for group in grouped.values():
        group.sort(key=lambda table: (table["caption_distance_pt"], table["bbox"][1], table["bbox"][0]))
        for rank, table in enumerate(group):
            table["candidate_rank"] = rank
            table["candidate_fragment_count"] = len(group)
            ranked.append(table)
    return ranked


def make_reading_markdown(source_name: str, pages: list[dict[str, Any]]) -> str:
    lines = [
        f"# Reading view: {source_name}",
        "",
        "<!-- Generated reading view. Source words and coordinates are in lines.jsonl. -->",
        "<!-- Candidate labels are not verified scientific or structural claims. -->",
        "",
    ]
    for page in pages:
        lines.extend([f"## PDF page {page['pdf_page']}", ""])
        for block in page.get("blocks", []):
            if block["role"] in {"header_candidate", "footer_candidate"}:
                continue
            anchor = f"`{block['block_id']}` · `{block['role']}` · bbox `{block['bbox']}`"
            lines.extend([anchor, "", block["text"], ""])
    return "\n".join(lines)
