#!/usr/bin/env python3
"""Synthetic unit tests for layout primitives; not an official case or answer."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from argparse import Namespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from layout import (  # noqa: E402
    Line,
    Word,
    apply_section_paths,
    classify_lines,
    extract_formula_candidates,
    extract_table_candidates,
    mark_running_lines,
    order_page_lines,
    parse_bbox_xhtml,
)
from result_contract import expected_fields, initialize, validate  # noqa: E402
from pdf_parse import (  # noqa: E402
    ToolError,
    ocr_page,
    parse_pdf,
    serialize_original_text_layers,
    serialize_pages,
)


def line(text: str, x0: float, y0: float, x1: float, source: str = "b") -> Line:
    words = []
    cursor = x0
    tokens = text.split(" ")
    width = max(4.0, (x1 - x0 - 3 * (len(tokens) - 1)) / max(len(tokens), 1))
    for token in tokens:
        words.append(Word(token, cursor, y0, cursor + width, y0 + 10))
        cursor += width + 3
    return Line(words=words, source_block=source)


def page(number: int, lines: list[Line], width: float = 600, height: float = 800) -> dict:
    return {
        "pdf_page": number,
        "width": width,
        "height": height,
        "lines": lines,
        "extraction_method": "synthetic_unit_test",
    }


class LayoutTests(unittest.TestCase):
    def test_two_columns_respect_spanning_title(self) -> None:
        title = line("A spanning title", 130, 20, 470, "title")
        left_1 = line("left one", 45, 100, 265, "left")
        left_2 = line("left two", 45, 120, 265, "left")
        right_1 = line("right one", 335, 100, 555, "right")
        right_2 = line("right two", 335, 120, 555, "right")
        target = page(1, [right_2, left_2, title, right_1, left_1])
        ordered = order_page_lines(target)
        self.assertEqual(
            [item.text for item in ordered],
            ["A spanning title", "left one", "left two", "right one", "right two"],
        )
        self.assertEqual({item.column for item in ordered[1:3]}, {"cL"})
        self.assertEqual({item.column for item in ordered[3:]}, {"cR"})

    def test_sparse_two_columns_do_not_fall_back_to_y_order(self) -> None:
        left = line("left", 45, 100, 265, "left")
        right_higher = line("right", 335, 80, 555, "right")
        target = page(1, [right_higher, left])
        ordered = order_page_lines(target)
        self.assertEqual([item.text for item in ordered], ["left", "right"])

    def test_three_columns_recursive_cut(self) -> None:
        lines = [
            line("left", 25, 100, 160),
            line("middle", 225, 100, 375),
            line("right", 440, 100, 575),
        ]
        target = page(1, list(reversed(lines)))
        ordered = order_page_lines(target)
        self.assertEqual([item.text for item in ordered], ["left", "middle", "right"])

    def test_running_header_marked_not_deleted(self) -> None:
        pages = []
        for number in (1, 2):
            header = line(f"Journal 2024 page {number}", 160, 8, 440, "header")
            body = line("Body text remains in the reading view", 45, 100, 555, "body")
            pages.append(page(number, [body, header]))
        keys = mark_running_lines(pages)
        self.assertTrue(keys)
        self.assertEqual(
            [next(item for item in p["lines"] if item.y0 < 20).role for p in pages],
            ["header_candidate"] * 2,
        )
        self.assertEqual(sum(len(p["lines"]) for p in pages), 4)

    def test_unicode_formula_and_caption(self) -> None:
        formula = line("E = α β² (2.1)", 100, 100, 400)
        caption = line("Figure 3. Measured spectrum", 50, 150, 450, "caption")
        target = page(1, [formula, caption])
        order_page_lines(target)
        classify_lines([target])
        apply_section_paths([target])
        formulas = extract_formula_candidates([target])
        self.assertEqual(formula.role, "formula_candidate")
        self.assertEqual(formulas[0]["equation_number"], "2.1")
        self.assertIn("α β²", formulas[0]["raw_unicode_text"])
        self.assertEqual(caption.role, "figure_caption")

    def test_section_path_crosses_page_and_references(self) -> None:
        heading = line("1 Introduction", 45, 50, 555, "h")
        body_1 = line("First body paragraph", 45, 100, 555, "b1")
        body_2 = line("Continued on page two", 45, 60, 555, "b2")
        references = line("References", 45, 120, 555, "h2")
        entry = line("[1] A. Author, Title", 45, 160, 555, "r")
        pages = [page(1, [heading, body_1]), page(2, [body_2, references, entry])]
        for target in pages:
            order_page_lines(target)
        classify_lines(pages)
        outline = apply_section_paths(pages)
        self.assertEqual([item["title"] for item in outline], ["1 Introduction", "References"])
        self.assertEqual(body_2.section_path, ["1 Introduction"])
        self.assertEqual(entry.role, "reference_entry")

    def test_table_candidate_retains_cells_and_boxes(self) -> None:
        caption = line("Table 1. Synthetic values", 45, 40, 500, "caption")
        row_1 = Line(
            words=[Word("sample", 45, 100, 75, 110), Word("A", 80, 100, 88, 110), Word("1.20", 400, 100, 430, 110)],
            source_block="r1",
        )
        row_2 = Line(
            words=[Word("sample", 45, 120, 75, 130), Word("B", 80, 120, 88, 130), Word("2.40", 400, 120, 430, 130)],
            source_block="r2",
        )
        target = page(1, [caption, row_1, row_2])
        order_page_lines(target)
        classify_lines([target])
        apply_section_paths([target])
        tables = extract_table_candidates([target])
        self.assertEqual(len(tables), 1)
        self.assertEqual(tables[0]["caption"], "Table 1. Synthetic values")
        self.assertEqual(tables[0]["status"], "candidate_requires_visual_verification")
        self.assertEqual(len(tables[0]["rows"]), 2)
        self.assertTrue(all(row["cells"][0]["bbox"] for row in tables[0]["rows"]))

    def test_table_cells_split_across_physical_lines(self) -> None:
        caption = line("Table 2. Split physical lines", 45, 40, 500, "caption")
        physical = [
            Line([Word("A", 45, 100, 55, 110)], source_block="left1"),
            Line([Word("1.20", 400, 100, 430, 110)], source_block="right1"),
            Line([Word("B", 45, 120, 55, 130)], source_block="left2"),
            Line([Word("2.40", 400, 120, 430, 130)], source_block="right2"),
        ]
        target = page(1, [caption] + physical)
        order_page_lines(target)
        classify_lines([target])
        apply_section_paths([target])
        tables = extract_table_candidates([target])
        self.assertEqual(len(tables), 1)
        self.assertEqual(
            [[cell["text"] for cell in row["cells"]] for row in tables[0]["rows"]],
            [["A", "1.20"], ["B", "2.40"]],
        )
        self.assertEqual(len(tables[0]["rows"][0]["source_line_ids"]), 2)

    def test_bbox_xhtml_parser_preserves_unicode(self) -> None:
        payload = b"""<?xml version='1.0'?><doc><page width='200' height='300'><flow><block><line><word xMin='1' yMin='2' xMax='20' yMax='12'>\xce\xb1\xc2\xb2</word></line></block></flow></page></doc>"""
        pages = parse_bbox_xhtml(payload)
        self.assertEqual(pages[0]["lines"][0].text, "α²")
        self.assertEqual(pages[0]["lines"][0].as_dict(1)["bbox"], [1.0, 2.0, 20.0, 12.0])

    def test_mixed_wrapped_and_unwrapped_xhtml_lines_are_both_kept(self) -> None:
        payload = b"""<doc><page width='200' height='300'><flow><block><line><word xMin='1' yMin='2' xMax='20' yMax='12'>wrapped</word></line></block></flow><line><word xMin='1' yMin='20' xMax='20' yMax='30'>loose</word></line></page></doc>"""
        pages = parse_bbox_xhtml(payload)
        self.assertEqual([item.text for item in pages[0]["lines"]], ["wrapped", "loose"])

    def test_same_caption_multiple_table_runs_are_preserved(self) -> None:
        caption = line("Table 3. Fragmented candidate", 45, 40, 500, "caption")
        rows = []
        for index, y in enumerate((100, 120, 230, 250)):
            rows.append(
                Line(
                    [Word(str(index), 45, y, 55, y + 10), Word(str(index + 10), 400, y, 430, y + 10)],
                    source_block=f"r{index}",
                )
            )
        target = page(1, [caption] + rows)
        order_page_lines(target)
        classify_lines([target])
        apply_section_paths([target])
        tables = extract_table_candidates([target])
        self.assertEqual(len(tables), 2)
        self.assertEqual([item["candidate_rank"] for item in tables], [0, 1])
        self.assertTrue(all(item["candidate_fragment_count"] == 2 for item in tables))


class ContractTests(unittest.TestCase):
    def test_contract_init_and_validation(self) -> None:
        case = {
            "case_id": "synthetic-demo",
            "output_contract": {
                "type": "object",
                "properties": {
                    "answer": {
                        "type": "object",
                        "properties": {"value": {"type": "string"}, "source_ids": {"type": "array"}},
                        "required": ["value", "source_ids"],
                    },
                    "case_id": {"type": "string"},
                    "status": {"type": "string"},
                    "sources": {"type": "array"},
                    "uncertainty": {"type": "array"},
                    "change_records": {"type": "array"},
                },
                "required": ["answer", "case_id", "status", "sources", "uncertainty", "change_records"],
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            case_path = root / "case.json"
            result_path = root / "result.json"
            case_path.write_text(json.dumps(case), encoding="utf-8")
            result = initialize(case_path, result_path)
            self.assertEqual(result["case_id"], "synthetic-demo")
            self.assertEqual(result["status"], "partial")
            self.assertTrue(result["change_records"])
            self.assertIsNone(result["answer"]["value"])
            result["answer"]["value"] = "illustrative only"
            result["answer"]["source_ids"] = None
            result["status"] = "success"
            result["sources"] = [{"pdf_page": 1, "line_id": "p0001_l0000"}]
            result["uncertainty"] = []
            result_path.write_text(json.dumps(result), encoding="utf-8")
            errors, _ = validate(case_path, result_path)
            self.assertTrue(any("result.answer.source_ids" in error for error in errors))
            result["answer"]["source_ids"] = []
            result_path.write_text(json.dumps(result), encoding="utf-8")
            errors, _ = validate(case_path, result_path)
            self.assertEqual(errors, [])
            self.assertEqual(expected_fields(case["output_contract"])[0], "answer")


    def test_optional_property_may_be_omitted(self) -> None:
        example = Path(__file__).resolve().parents[1] / "examples" / "minimal_case.json"
        case = json.loads(example.read_text(encoding="utf-8"))
        case["output_contract"]["properties"]["note"] = {"type": "string"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            case_path = root / "case.json"
            result_path = root / "result.json"
            case_path.write_text(json.dumps(case), encoding="utf-8")
            result = initialize(case_path, result_path)
            result.pop("note")
            result["answer"] = {"value": "done", "source_ids": []}
            result["sources"] = [{"pdf_page": 1}]
            result["uncertainty"] = []
            result_path.write_text(json.dumps(result), encoding="utf-8")
            errors, _ = validate(case_path, result_path)
            self.assertEqual(errors, [])

    def test_invalid_and_padded_success_status_are_safe(self) -> None:
        example = Path(__file__).resolve().parents[1] / "examples" / "minimal_case.json"
        case = json.loads(example.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            case_path = root / "case.json"
            result_path = root / "result.json"
            case_path.write_text(json.dumps(case), encoding="utf-8")
            result = initialize(case_path, result_path)
            result["answer"] = {"value": "done", "source_ids": []}
            result["uncertainty"] = []
            result["status"] = 123
            result_path.write_text(json.dumps(result), encoding="utf-8")
            errors, _ = validate(case_path, result_path)
            self.assertTrue(any("status" in error for error in errors))
            result["status"] = "success "
            result["sources"] = []
            result_path.write_text(json.dumps(result), encoding="utf-8")
            errors, _ = validate(case_path, result_path)
            self.assertTrue(any("successful result" in error for error in errors))

    def test_closed_schema_missing_runtime_fields_fails_at_initialization(self) -> None:
        case = {
            "case_id": "closed",
            "output_contract": {
                "type": "object",
                "properties": {"answer": {"type": "string"}},
                "required": ["answer"],
                "additionalProperties": False,
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            case_path = root / "case.json"
            case_path.write_text(json.dumps(case), encoding="utf-8")
            with self.assertRaises(ValueError) as caught:
                initialize(case_path, root / "result.json")
            self.assertIn("runtime-required fields", str(caught.exception))
            self.assertFalse((root / "result.json").exists())


class ParserSafetyTests(unittest.TestCase):
    def test_pre_ocr_text_layer_has_separate_ids_and_is_not_lost(self) -> None:
        original = line("original text layer", 45, 100, 300, "original")
        recognized = line("OCR reading layer", 45, 100, 300, "ocr")
        recognized.method = "tesseract_ocr"
        recognized.words[0].confidence = 95.0
        target = page(1, [recognized])
        target["text_layer_lines"] = [original]
        target["ocr_applied"] = True
        target["extraction_method"] = "tesseract_ocr_with_rendered_page"
        order_page_lines(target)
        classify_lines([target])
        apply_section_paths([target])
        original_rows = serialize_original_text_layers([target])
        page_rows, line_rows, _ = serialize_pages([target])
        self.assertEqual(original_rows[0]["text"], "original text layer")
        self.assertEqual(original_rows[0]["line_id"], "p0001_text_l0000")
        self.assertEqual(line_rows[0]["text"], "OCR reading layer")
        self.assertEqual(page_rows[0]["text_layer_line_count"], 1)
        self.assertEqual(page_rows[0]["text_layer_line_ids"], ["p0001_text_l0000"])

    def test_ocr_lines_in_same_paragraph_share_a_block(self) -> None:
        tsv = (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
            "5\t1\t2\t1\t1\t1\t10\t20\t30\t10\t90\tFirst\n"
            "5\t1\t2\t1\t2\t1\t10\t40\t30\t10\t90\tsecond\n"
        )
        with patch("pdf_parse.run_command", return_value=tsv):
            lines = ocr_page(1, Path("synthetic.png"), "eng", 3, 72, 5, [])
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].source_block, lines[1].source_block)
        target = page(1, lines)
        order_page_lines(target)
        classify_lines([target])
        apply_section_paths([target])
        self.assertEqual(len(target["blocks"]), 1)

    def test_page_count_mismatch_fails_before_guessing_page_indices(self) -> None:
        payload = b"<doc><page width='200' height='300'><flow><block><line><word xMin='1' yMin='2' xMax='20' yMax='12'>one</word></line></block></flow></page></doc>"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "synthetic.pdf"
            pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
            args = Namespace(pdf=pdf, out=root / "out", timeout=5)
            with patch("pdf_parse.pdf_info", return_value={"Pages": "2"}), patch(
                "pdf_parse.run_command", return_value=payload
            ):
                with self.assertRaises(ToolError) as caught:
                    parse_pdf(args)
            self.assertIn("Page mapping is unsafe", str(caught.exception))
            early = json.loads((root / "out" / "parse.json").read_text(encoding="utf-8"))
            self.assertEqual(early["status"], "partial")


if __name__ == "__main__":
    unittest.main()
