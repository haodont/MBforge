# Extract 性能：基线、第一项优化与下一步（2026-10-16）

## 基线

- Harness：`scripts/bench_extract.py`（运行时 monkeypatch 计时/计数，零 `src/` 改动）。
- 快照：`docs/qa/bench-extract-baseline.json`。
- 环境：RTX 3070 Ti Laptop，torch 2.11.0+cu128，onnxruntime 1.26.0，ultralytics 8.4.150。
- 语料：`CN120329282A`(113p) / `US20210128561A1`(67p) / `WO2022152853A1`(66p)，各 3 次取中位数。
- 复现：`uv run python scripts/bench_extract.py`；**退出码 0 = 三次指纹逐字节一致**。

## 第一项优化：`page_text` 识别前过滤（已实施）

`src/mbforge/foundation/inference/ocr/page_text.py::read_text_in_boxes` 原先对整页检测出的
**每一行**都跑识别模型，之后才按 layout 文本区域丢弃区域外的行（源码注释称这类行约占 38%）。
现改为：检测仍整页跑一次，但**先按区域过滤，只识别区域内的行**。新增 `_region_for_box`，
让预过滤与最终组装共用同一条中心点判定，二者不可能分歧。**输出不变**。

| 文档 | wall（前→后） | `ocr.page_text`（前→后） | 指纹 |
|---|---|---|---|
| CN120329282A | 169.6 → 150.2 s（−11.4%） | 136.1 → 93.9 s（−31.1%） | 逐字节一致 |
| US20210128561A1 | 96.2 → 88.4 s（−8.1%） | 76.2 → 67.4 s（−11.6%） | 逐字节一致 |
| WO2022152853A1 | 72.2 → 70.9 s（−1.7%） | 54.6 → 51.6 s（−5.5%） | 逐字节一致 |

**测量噪声**：笔记本 GPU 长时间满载会热降频，跨轮次绝对值有 ±10% 漂移（优化后那一轮里
非目标模型反而慢 4–13%）。因此 wall 收益是保守下界；干净信号是 `ocr.page_text` 本身。

## 分支探针（否决了"流水线化 layout 分支"）

单独运行两条生产者分支（CN，113 页，均为优化后代码）：

- layout 分支（渲染+Hiro+MolDet+文本/表格 OCR）：**82.1 s**
- molecule 分支（渲染+MolDet+MolParser+标签 OCR）：**109.6 s**

单独相加 191.7 s，两条并发时 wall 150.2 s —— 二者确有重叠但相互争用。
**molecule 分支是天花板**，layout 分支不是。因此"给 layout 分支做跨页流水线以隐藏其渲染/检测"
在当前语料上**不会带来收益**（且会加剧单卡 GPU 争用），故未实施。

## 下一步：真正的瓶颈在 molecule 分支的标签 OCR

优化后 CN 的单项累计耗时（中位数）：

| 项 | ms | 调用数 |
|---|---|---|
| ocr.labels（crop 标签 OCR） | 146 652 | 746 |
| ocr.page_text | 93 851 | 139 |
| molparser | 65 382 | 803 crops |
| moldet | 29 360 | 226 图 |
| slanet | 17 180 | 26 表 |

`ocr.labels` 是**单项最大**，且是 molecule 分支的关键路径。它的结构性问题：

1. 每张 crop offcut 一次独立引擎调用，torch 引擎**进程内串行**（`_ENGINE_LOCK`），
   `ocr_workers` 对 torch 引擎无效（强制 1 worker）；只能靠与 MolParser/MolDet 的线程重叠，
   无法并行加速。
2. 约 200 ms/次，且日志显示**大量 offcut 的检测结果为空**——这些调用白花。
3. 该引擎启用了方向分类（Cls），page-text 引擎则刻意关闭。

可能的后续方向（均需接受"可能改变结果"的取舍，须用指纹验证）：

- 收紧"该 offcut 是否有可读标签"的预判，减少空检测调用（行为风险：可能漏掉真实标签）。
- 调整标签引擎的 det 参数，避免小 offcut 被上采样（行为风险：检测框变化）。
- 标签 OCR 换用 onnxruntime CPU 引擎 + 多 worker，把 OCR 挪出 GPU（行为风险：换引擎换结果）。
- 去掉每页重复的渲染与 MolDet（CN 共约 22 s GPU 工作）——但两分支 DPI 不同（144 vs 200），
  共享渲染会改变结果，无法保证指纹不变。

以上任一项都可以用现有 harness 直接验证"更快 + 指纹不变"。

## 2026-11-16 复核：基线补齐与一处不确定性回归

同一语料（CN120329282A，113 页，2 次），当前代码树：wall 中位 **137.6 s**；`ocr.labels` 106.1 s/746、
`ocr.page_text` 98.5 s/139、`molparser` 74.0 s/803、`moldet` 30.2 s/226、`slanet` 21.1 s/26、
`hiro` 16.3 s/113、`render.pixmap` 11.4 s/226、`render.layout` 5.1 s/113。权重 sha 与上述基线一致
（moldet `45d9…`、hiro `bf66…`、molparser `391f…`、slanet `8a8a…`），计数与"每页两次渲染、
MolDet 两次"的结论一致。快照：`.tmp/bench-current-tree.json`。

**观测缺口已补**：`scripts/bench_extract.py` 的 `environment.config` 现在记录
`moldet.ocr_workers`、`ocr.labels.torch_tuning`（取自 `crop_labels.TORCH_ENGINE_TUNING`，引擎构造
与实际记录同一来源）和 `ocr.page_text.tuning`。此前 `use_cls` / `limit_side_len` 只存在于文件名，
无法从快照复现。

**本轮发现的回归**：这次基线 `deterministic: False`。同进程两次 run 的 `geometry_sha256`、
`crops_sha256` 与全部非 molecule 证据逐字节相同，只有 3/806 个分子名在"有名"和"留在
`ocr_labels_unassigned`"之间翻转。根因是 `crop_processor._archive_and_build_result` 在 MolParser
批次构建结果时读 `crop.ocr_slot`，而该 slot 由标签 OCR 池异步填充——同一个绘图有没有编号，取决
于 OCR 回调是否先于批次刷新。修法：构建结果时不再命名，全部命名收敛到 `enrich_ocr_labels`
（它在所有 OCR future join 之后整页裁决）。验证：同语料 2 次 run `deterministic: True`，
`tests/unit` 500 passed，新增回归测试在修复前失败（`assert ['1', '1'] == []`：同一编号同时命名了两张图）。

修后那一轮 wall 为 170 s，但当时 GPU 被桌面进程占用（SM 780/1785 MHz），且各模型耗时按同比例
上涨，计数不变；该数字不作为性能结论，标签 OCR 批量化的对照仍以 137.6 s 那轮为准。

### 2026-11-16 工具：一次命令给出可比较的证据

`scripts/bench_extract.py` 现在把"这次测量在什么条件下成立"一起落盘，避免再靠人工取证：

- `environment.git`（commit + dirty 文件数）、`models_sha256`、`corpus[].sha256`：基准指向确定的代码与权重。
- 每次 run 前后各一次 `nvidia-smi` 快照**加一次运行期采样**（`GpuSampler`，5 s 间隔）：
  `clocks_sm_median/clocks_sm_min`、`temperature_max`、`utilization_median`、
  `throttle_reasons`、`other_compute_processes_max`。边界快照读到的只是空闲时钟（实测 210 MHz），
  运行期中位数才说明 GPU 当时的状态（实测 780/1785 MHz）。
- 不确定性失败不再只是 `deterministic: false`：`fingerprint_diff` 按 evidence id 列出
  `geometry` / `molecules` / `crops` 的差异条目（含前后值，默认 20 条上限），直接指向"哪一行变了"。
  `fingerprint_rows` 与 `fingerprint` 分离，哈希载荷保持原样，历史 `*_sha256` 仍可比。
- `--compare <baseline.json>`：逐模型 `ms_before → ms_after`、调用数、wall、指纹是否变化；
  权重与基线不一致时显式警告"不可比"。

### 噪声地板：同一份代码连测两次

同一棵树（修复后）、同一语料、各 2 次 run，两份快照对比：wall 104.4 → 102.3 s（−2%），
指纹**逐字节相同**，而单项累计耗时的漂移为 `hiro` −1%、`moldet` +0.8%、`slanet` +3.9%、
`ocr.labels` +3.5%、`ocr.page_text` −2.0%、**`molparser` +12.8%**。

结论（也是后续优化的验收线）：**单项 < 13% 的改善不足以证明自己**。标签 OCR 批量化要以
`ocr.labels` 的中位数下降 + 指纹不变共同判定，并至少重复两次；wall 单独看没有意义。

当前基线（`.tmp/bench-1116-final.json`，运行期 GPU 时钟中位 780/1785 MHz，峰值 61 °C）：
wall 102.3 s；`ocr.labels` 78.2 s/746、`ocr.page_text` 74.4 s/139、`molparser` 53.4 s/803、
`moldet` 21.8 s/226、`slanet` 16.4 s/26、`hiro` 11.4 s/113、`render.pixmap` 9.5 s/226、
`render.layout` 4.3 s/113。此前 137.6 s / 104.4 s 两轮是不同桌面负载下的读数，不作为性能结论。
