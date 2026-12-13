# Research PDF Evidence Parser

一个可被 Agent 调用的科研 PDF 证据化解析 Skill。核心脚本以 Poppler 坐标化文字层为输入，重建多栏阅读顺序，保留章节、题注、公式与表格候选的页码和坐标，并对无可用文字层的页面提供 OCR 回退。它解决的是文献解析与证据定位，不替代具体案例的科学判断。

## 1. 文件与复用

```text
SKILL.md                      Agent 触发与运行流程
scripts/pdf_parse.py          PDF 解析 CLI
scripts/layout.py             坐标、排序、结构和候选识别
scripts/query_blocks.py       按页/章节/正则/角色检索区块
scripts/result_contract.py    契约检查、partial 初始化和结果校验
scripts/validate_skill.py     文本提交包、大小和凭证自检
examples/README.md            最小调用示例（非正式案例）
tests/test_core.py            合成单元测试
SUBMISSION.md                 本题交付说明
```

解析器版本为 `1.0.0`。核心无网络访问、无第三方 Python 包依赖，可从任意目录通过绝对路径调用；`pdf_parse.py` 会将同目录的 `layout.py` 加入模块路径，不需要安装包或设置 `PYTHONPATH`。

## 2. 环境、版本与安装

### 必需

- Python **3.10+**，仅使用标准库。
- Poppler 工具：`pdfinfo`、`pdftotext`、`pdftoppm`。建议使用 **22.02 或更新版本**；必须支持 `-bbox-layout` 和 `-singlefile`。实际工具版本写入每次运行的 `parse.json`，便于复现。

Ubuntu/Debian：

```bash
apt-get update && apt-get install -y poppler-utils
```

macOS（Homebrew）：

```bash
brew install poppler
```

### 可选 OCR

- Tesseract **4+**（建议 5.x）及与实际语言匹配的 traineddata。TSV 输出用于保留词坐标和置信度。

```bash
apt-get install -y tesseract-ocr tesseract-ocr-eng
# 中文扫描件仅在确有需要时另装：tesseract-ocr-chi-sim
```

不安装 Tesseract 时，文本型 PDF 仍可解析；需要 OCR 的页面会渲染并记录 `ocr_unavailable`，状态为 `partial`，不会伪造识别文字。

检查环境：

```bash
python --version
pdfinfo -v
pdftotext -v
tesseract --version
tesseract --list-langs
```

组织方固定镜像的版本若与上述推荐不同，以实际 `resources.yaml` 和镜像为准，不应为追求版本一致而覆盖受控运行环境。

## 3. 快速调用

```bash
python scripts/pdf_parse.py \
  --pdf '/path/to/paper.pdf' \
  --out '/path/to/work/paper' \
  --ocr auto --ocr-lang eng
```

常用选项：

| 选项 | 默认值 | 说明 |
|---|---:|---|
| `--ocr auto/all/none` | `auto` | 稀疏页 OCR、全部 OCR 或禁用 OCR |
| `--ocr-lang` | `eng` | 已安装的 Tesseract 语言，可写 `eng+chi_sim` |
| `--ocr-psm` | `3` | Tesseract 页面分割模式 |
| `--dpi` | `300` | 页面渲染和 OCR 分辨率 |
| `--render-pages` | 空 | 额外渲染页，1 基，如 `1,3-5` |
| `--skip-ocr-pages` | 空 | 明确保留文字层的页，空格分隔 |
| `--timeout` | `90` | 每个外部命令的超时秒数 |

退出码：生成 `success` 或 `partial` 解析产物为 `0`；文件、工具、加密或 XML 等致命错误为 `1`，同时尽量写入 `status=unavailable` 的 `parse.json`。`partial` 不等于工具崩溃，应读取 `issues` 判断可人工接管的位置。

检索与结果契约：

```bash
python scripts/query_blocks.py --root '/path/to/work/paper' \
  --pattern 'Table 2|confidence interval' --context 2
python scripts/result_contract.py inspect --case /input/case.json
python scripts/result_contract.py init --case /input/case.json --out /app/output/result.json
python scripts/result_contract.py validate --case /input/case.json --result /app/output/result.json
```

`result_contract.py` 支持常见的字段列表、字段映射和 JSON Schema 风格 `properties/required`，并递归校验 `type/properties/required/items/enum/additionalProperties`。`$ref/allOf/anyOf/oneOf` 等组合不会被静默解释：初始化会要求人工处理，校验会明确标出未覆盖分支。复杂契约始终以任务原文为准；校验通过只表示已实现的结构和定位检查通过，不证明答案科学正确。

## 4. 输出结构与坐标

所有 JSON/JSONL/Markdown 均为 UTF-8。运行目录可含 PNG；提交 Skill 本身严格为文本。

- `parse.json`：状态、源文件名/大小/SHA-256、PDF 元数据、目录、逐页索引、工具版本、问题与不确定性。
- `lines.jsonl`：当前阅读层一行一个 JSON；包含 `line_id`、`pdf_page`、`bbox`、`text`、`raw_words`、`role`、`column`、`reading_index`、`section_path` 和提取来源。
- `text-layer-lines.jsonl`：OCR 前的原文字层，行号采用 `p0001_text_l0000` 形式独立命名，避免 OCR 阅读层覆盖或混淆原始文字层；未执行 OCR 时为空文件。
- `blocks.jsonl`：阅读顺序区块，包含 `block_id`、`line_ids`、原文与章节路径。
- `document.md`：便于阅读的来源锚点文本；页眉页脚候选不进入此视图，但仍在行级证据中。
- `tables.json`：表题关联、视觉行和单元格级坐标；`markdown_unverified` 仅供核查，不是已确认的列表格。
- `formulas.json`：原始 Unicode、公式编号候选、bbox；`latex=null` 表示未做推断。
- `pages/`：OCR 或显式请求的渲染页。
- `run.log`：实际外部命令类型、退出码和耗时。

坐标原点为页面左上，顺序为 `[x0,y0,x1,y1]`，单位为 PDF point；OCR 像素坐标按 `72/dpi` 转换。`pdf_page` 从 1 开始，始终指物理 PDF 页。逐词对象保留提取器原始 Unicode 和置信度；`text` 是供阅读的空格连接视图，不能替代词级档案。

## 5. 方法与异常处理

1. **坐标提取**：`pdftotext -bbox-layout` 产生页、流、物理块、行和词。若缺少 flow/block 包装，会尝试恢复行，而不是静默丢页。
2. **重复边距识别**：对页首/页尾文字做大小写、空白和数字归一化，仅在跨页重复达到阈值时标为页眉/页脚候选。原始行永不删除。
3. **阅读顺序**：跨页中线的宽行作为跨栏元素分隔水平带；带内通过递归垂直空白切分（XY-cut）排序，多栏按左栏至右栏、栏内按纵向顺序输出。
4. **结构候选**：编号和常见英文/中文标题形成章节路径；题注、公式、脚注和首页标题均带候选语义。参考文献条目保留在 References 章节路径下。
5. **表格候选**：先合并基线相近的物理行以恢复视觉行，再依据自适应词间距切分单元格，并关联最近表题。同一表题的多个候选行组全部保留，按 `caption_distance_pt` 和 `candidate_rank` 排序，防止把真实表格片段当作重复项删除。该步骤不推断合并单元格或多层表头；无表题的对齐正文不自动声明为表格。
6. **OCR 回退**：稀疏文字页先渲染，再调用 Tesseract TSV；OCR 阅读层与原文字层分别持久化。保留低置信词和 OCR 失败。语言包缺失时选择可用语言并记录，不把其他语言识别结果当作可靠原文。
7. **失败分级**：材料缺失、加密、无文字层、OCR 不可用、渲染失败、稀疏文本、低置信 OCR 和 Unicode 异常分别记录。页数/页序映射不一致会失败关闭，不按列表位置猜页。只要仍有解析 issue，`parse.json` 就不报未降级的 `success`；关键结果未核实时案例结果应标为 `partial`。

## 6. 适用范围与限制

适用于有文本层的单栏、双栏和规则多栏科研论文，以及安装 OCR 后的常规扫描页。以下情况必须视觉核查或使用专用工具：

- 复杂嵌栏、旋转页、文本与图像覆盖、非标准阅读顺序；
- 无表题表格、跨页续表、嵌套/合并单元格、无线表的多层表头；
- 数学语义、上下标精确保真和 LaTeX 重建；
- 手写内容、低分辨率扫描、未安装语言的 OCR；
- 加密或访问受限 PDF（不会绕过控制）。

跨页段落/表格不会被自动拼成已确认结构。图像中的科学曲线和数值不做无任务要求的理解；只有实际任务要求时才进一步分析。

## 7. 自查与维护

```bash
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -v
python scripts/validate_skill.py .
```

单元测试采用代码内合成坐标和 XHTML，不使用正式案例、白板或预写答案。修改排序、表格或契约逻辑后必须重跑；新增 PDF 版式应添加能暴露原问题的最小合成测试。实际 PDF 端到端测试可在提交包外生成临时文件，不要将 PDF 或正式运行输出放入 Skill 提交目录。

最小输入、调用和示意输出见 [examples/README.md](examples/README.md)。Agent 在正式评测中的完整步骤见 [SKILL.md](SKILL.md)。
