# 最小调用示例（合成接口演示）

> 本页仅演示输入、命令和输出接口，不是组织方正式案例、正式运行结果或论文答案。`paper.pdf` 路径、行号、坐标、引文和哈希均为示意值。

## 输入

[`minimal_case.json`](minimal_case.json) 给出 `case_id=synthetic-interface-example`、一个假设 PDF 路径，以及包含 `answer/case_id/status/sources/uncertainty/change_records` 的 `output_contract`。实际运行时以 `/input/case.json` 和实际材料为准。

## 调用

```bash
# 1. 先保存可接管的部分结果
python scripts/result_contract.py init \
  --case examples/minimal_case.json --out /tmp/pdf-skill-example-result.json

# 2. 对实际存在的 PDF 解析；此处的路径只是接口示意
python scripts/pdf_parse.py --pdf '/path/to/paper.pdf' \
  --out '/tmp/pdf-skill-example-parsed' --ocr auto

# 3. 检索所需证据
python scripts/query_blocks.py --root '/tmp/pdf-skill-example-parsed' \
  --pattern 'example' --context 1

# 4. 填回契约后校验
python scripts/result_contract.py validate \
  --case examples/minimal_case.json --result /tmp/pdf-skill-example-result.json
```

## 示意输出

以下是**手工构造的接口示例**，并未由上述假设 PDF 生成。它展示一个仍需视觉核验的 `partial` 结果，因此第 4 步的结构校验可以通过，但不代表科学内容已核实。

```json
{
  "answer": {
    "value": "ILLUSTRATIVE_TEXT_ONLY",
    "source_ids": ["example#p0001_l0000"]
  },
  "case_id": "synthetic-interface-example",
  "status": "partial",
  "sources": [
    {
      "source_id": "example#p0001_l0000",
      "file_name": "paper.pdf",
      "sha256": "EXAMPLE_NOT_A_REAL_HASH",
      "pdf_page": 1,
      "line_ids": ["p0001_l0000"],
      "bbox": [10.0, 20.0, 100.0, 30.0],
      "quote": "ILLUSTRATIVE_TEXT_ONLY",
      "extraction_method": "example_only"
    }
  ],
  "uncertainty": [
    "Interface illustration only; no PDF was read and no visual verification was performed."
  ],
  "change_records": [
    {
      "action": "illustrate_interface",
      "detail": "Synthetic example; not an execution record."
    }
  ]
}
```
