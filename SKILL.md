---
name: research-pdf-evidence-parser
description: Parse actual scientific PDFs with coordinate-traceable text, multi-column reading order, section/caption/formula/table candidates, and OCR fallback. Use for科研 PDF 解析、翻译、基于原文问答、实验数据或参考文献提取、图表公式定位，以及任何要求页码证据或原文核验的文献任务。
---

# 科研 PDF 证据化解析

## 目标与边界

读取评测实际提供的 PDF 和任务书，完成当次要求的解析、翻译、问答、提取或知识结构化。此 Skill 不含正式案例答案，也不能用文件名、领域标签或常识代替原文。

核心产物同时保留两种视图：

- **原始证据层**：逐词 Unicode、逐行文字、1 基 PDF 页码、坐标、提取方法和候选标签；任何后处理都不覆盖该层。
- **阅读与答题层**：跨栏/栏内排序后的区块、章节路径和按任务组织的结果；关键结论通过行号、区块号和坐标回到证据层。

表格与公式识别默认是候选，不是已验证结构。页眉页脚候选只从阅读视图隐藏，永不从证据层删除。

## 强制流程

### 1. 先确定契约并保存可接管的 partial 结果

列出 `/input`，读取实际 `/input/case.json` 和 `task.md`。识别 PDF、附件、用户问题、语言、输出格式及 `output_contract` 的全部原始字段；不得用自己偏好的答案格式覆盖契约。

```bash
mkdir -p /app/work /app/output
python /skills/weekly-skill/scripts/result_contract.py inspect --case /input/case.json
python /skills/weekly-skill/scripts/result_contract.py init \
  --case /input/case.json --out /app/output/result.json
```

若 `result.json` 已存在，先读取并续作；不要在未检查时 `--force` 覆盖。契约较复杂时，以 `case.json`/`task.md` 原文为准，初始化脚本只处理常见结构。最终必须保留所有原始字段和准确的 `case_id`，并包含 `status`、`sources`、`uncertainty`、`change_records` 或任务指定的同义字段。

### 2. 对实际 PDF 建立坐标证据层

对每个相关 PDF 使用独立目录。路径要加引号，不能根据标签猜文件内容。

```bash
python /skills/weekly-skill/scripts/pdf_parse.py \
  --pdf '/input/actual-paper.pdf' \
  --out '/app/work/parsed/actual-paper' \
  --ocr auto --ocr-lang eng
```

中文或混合语言扫描件先检查 `tesseract --list-langs`，只在语言包已安装时使用如 `eng+chi_sim`；缺失时记录回退，不声称完成对应语言 OCR。已知为纯文本 PDF 可 `--ocr none` 节省时间。默认 `auto` 会对稀疏文字页渲染并尝试 OCR。

先读 `parse.json` 的 `status`、`issues`、`document.page_count`、`outline` 和统计，再按需检索，不要无差别把全文塞入上下文：

```bash
python /skills/weekly-skill/scripts/query_blocks.py \
  --root '/app/work/parsed/actual-paper' --pattern 'Table 2|sample size' --context 2
python /skills/weekly-skill/scripts/query_blocks.py \
  --root '/app/work/parsed/actual-paper' --page 4 --role table_caption
```

主要文件：

| 文件 | 用途 |
|---|---|
| `parse.json` | 来源哈希、页尺寸、目录、工具版本、问题、状态和统计 |
| `lines.jsonl` | 当前阅读层的每行原文、逐词坐标、阅读序号、角色、章节路径；最细证据层 |
| `text-layer-lines.jsonl` | OCR 前的原文字层，使用独立 `text` 行号命名空间；无 OCR 时为空文件 |
| `blocks.jsonl` | 排序后的段落/原子区块及 `line_ids` |
| `document.md` | 排除页眉页脚候选的阅读视图，仍保留来源锚点 |
| `tables.json` | 表题、视觉行、单元格文字和坐标；**未验证候选** |
| `formulas.json` | 原始 Unicode、公式编号候选和坐标；不自动编造 LaTeX |
| `pages/`、`run.log` | OCR/指定渲染页和实际工具调用记录 |

### 3. 对关键证据做定向版面核查

只在答题所涉页、表格/公式候选页、OCR 页、乱码页或阅读顺序可疑页渲染图像。页码始终是 1 基 PDF 物理页，不与论文印刷页码混用。

```bash
pdftoppm -f 4 -l 4 -r 200 -png -singlefile \
  '/input/actual-paper.pdf' '/app/work/check-page-4'
```

使用运行环境提供的图像/PDF 查看能力核查渲染页。若无法查看图像，保留坐标化候选，将相关结论标为部分完成并明确“未完成视觉核验”，不得写成已核验。

核查优先级：

1. **阅读顺序**：跨栏标题、左右栏起止、跨页续段、脚注和题注是否被拼入正文。错误时依据原始行坐标重排，并在修改记录说明。
2. **表格**：核对表题与表体对应关系、多层表头、合并单元格、空值、单位、脚注、跨页续表。`markdown_unverified` 只是把现有单元格顺序展开，不能据此推断列归属；复杂表格用嵌套行/列表或任务指定结构保留表头层级。
3. **公式与特殊字符**：逐个核对希腊字母、上下标、运算符、方程编号。只有图像和文字层一致时才给 LaTeX；否则保留 `raw_unicode_text` 和不确定性。本题默认只要求结构识别，科学含义仅在实际任务要求时分析。
4. **OCR/乱码**：低置信词（默认 `<60`）、替换字符 `�`、NUL 和异常空格必须对图核查；看不清就保留 `[illegible]` 或任务要求的占位并定位，不猜字。

### 4. 回答时绑定证据并区分知识状态

- 每个关键答案、提取记录或翻译段落携带 `source_ids`；在 `sources` 注册表给出文件名/哈希、PDF 页码、行或区块号、bbox、必要的原文短引和提取方法。
- 引文应逐字来自证据层；翻译与释义标为翻译/释义，不能伪装成原文引述。数字、单位、正负号、上下标和限定条件随结论保留。
- **未报告**：已检查任务界定的全文范围（含相关表、图注、附录/补充材料）后，源文确无该信息。
- **无法判断**：材料可读但证据不足、相互冲突或问题本身无唯一答案；列出冲突双方定位。
- **提取不完整/OCR 不确定**：内容可能存在，但当前解析或识别不足；不得归入“未报告”。
- **材料缺失**：指定 PDF、页或附件未提供，与工具运行失败分开记录。
- 检索无匹配只说明“未匹配”，不能单独证明“未报告”。结合目录、章节和相关图表做定向复核。

### 5. 写回结果并验证

按原 `output_contract` 填写 `/app/output/result.json`，不要用解析器的 `parse.json` 代替案例结果。推荐来源元素结构如下（字段名服从当次契约）：

```json
{
  "source_id": "paper.pdf#p0004_b0002",
  "file_name": "paper.pdf",
  "sha256": "来自 parse.json 的实际哈希",
  "pdf_page": 4,
  "block_id": "p0004_b0002",
  "line_ids": ["p0004_l0007"],
  "bbox": [50.0, 120.0, 280.0, 160.0],
  "quote": "仅填写实际提取的原文短引",
  "extraction_method": "pdftotext_bbox_layout"
}
```

状态含义：`success` 为所有必填项完成且关键证据已核；`partial` 为部分完成或仍有可定位的未核项；`unable_to_determine` 为可读材料不足以判断；`unavailable` 为材料/工具导致无法解析；`refused` 仅用于明确的访问或安全限制。表格/公式候选未经核验而直接影响答案时，不得报 `success`。

`change_records` 至少记录初始化、自动解析、人工/Agent 核查和实质修正；写明修正对象与原因，不记录虚构操作。`uncertainty` 在没有剩余不确定性时使用空数组，而不是删除字段。

若任务要求可编辑 Office、幻灯片或图示，另交真实可编辑文件及实际渲染的 PDF/PNG 预览；普通文本解析不额外制造这些文件。正式结果与要求的可编辑产物置于 `/app/output`，大型中间解析可留在 `/app/work`。

```bash
python /skills/weekly-skill/scripts/result_contract.py validate \
  --case /input/case.json --result /app/output/result.json
```

修正全部错误；警告涉及证据定位时也应处理。验证脚本不能证明科学答案正确，最终仍需逐项对照 `task.md`。

## 900 秒预算下的取舍

先初始化 partial、解析 PDF、覆盖所有必填答案，再核查高风险证据。优先保证原文准确和来源完整，不追求无任务价值的整页美化。长文先按目录和关键词定位；只在相关页做高分辨率渲染/OCR。每完成一个可验证阶段就写回结果，避免最后一步失败导致无产物。

## 明确限制

核心 XY-cut 适用于常见单栏、双栏和规则多栏论文；复杂嵌栏、跨页表格、无表题表格、任意旋转页面、数学语义和合并单元格不能仅靠启发式确定。加密 PDF 不绕过访问控制。核心脚本无第三方 Python 依赖；系统需要 Poppler，扫描页 OCR 另需 Tesseract。详细安装、接口和自查见 `README.md`。
