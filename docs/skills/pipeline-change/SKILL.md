---
name: pipeline-change
description: Change MBForge's extraction pipeline (layout, page text, molecules, activity readings) and prove the change — reproduce the defect from stored evidence, fix it at the lowest layer, pin it with one boundary test, measure it with the bench harness (noise floor + fingerprint gate), and re-extract only when the defect can be shown on new output. Use for "fix this extraction defect", "this reading is wrong/missing", "make extraction faster", "is this optimization real", "should I reingest", and before editing src/mbforge/foundation or service/pipeline.
---

# Pipeline change

One loop: evidence → defect → lowest-layer fix → one boundary test → measured
verification → recorded. Each section is a gate: do not start the next before the
previous one has an answer you can quote.

## 0. 红线

- 活性数值只来自 `query_activities`；印刷表、Markdown、截图只能解释「为什么缺」，不能当数据源。
- 有 run 在跑时不要改 `src/`：dev 后端热重载会把在途 run 记成 cancelled，只能 `run_control retry`。
  动手前看 `git status --short` 与 `find src -newermt "-5 minutes"`，工作树里可能有第二编辑者。
- 不为「改个名字」重抽取：`reingest_document` 会重铸 measurement id（human/agent 归属按读数保留，rule 重算）。
- 模型/OCR 失败必须显式失败，或明确降级为 enrichment；绝不静默产出空结果。
- 展示层修复不要顺手改数据管线，反之亦然。

## 1. 从证据到缺陷（先复现）

1. 定位读数：`query_activities(doc_id, metric=…)` → `activity_id`、`page_num`、`evidence_ids`、
   `reasons`、`unit_canonical`、`value_canonical`。
2. 缺结构：`explain_reading(doc_id, measurement_id)` 给出打印值、参考空间、候选图、reason 与下一步。
3. 看页面：`inspect_visual(page_image|page_text|page_molecules)`，引用拿到的 evidence/page id，
   不用像素里的东西当标识符。
4. 归类，四类修在不同层：
   - 没读到 → layout/OCR/检测（`foundation/inference/…`）；
   - 读错 → 解析与归一化（`service/pipeline/activity/…`）；
   - 没归属 → designation 绑定（`text_label_assignment`、association）；
   - 没入库 → 角色门/persist（`promote_structure` 而不是改 designation 逻辑）。

最小复现优先：`uv run python -c` 直接调生产函数（例如
`normalize_activity_measurement("IC50", "20.76 μM")`），比跑整篇快两个数量级。

## 2. 修在最低层

- 纯函数缺陷（归一化、解析、键空间）→ 只改函数，不动调用方。
- 归属缺陷 → 只改归属规则，不动命名或 OCR。
- 角色门误判 → `promote_structure` + 证据，不放开 role 判定。
- 一次一层；连带改动在同一提交说明里写明理由。

## 3. 一条边界测试

- 位置取能证明「外部可观察契约」的最高层（extraction/能力边界 > 私有 builder）。
- **先写字段契约，再写断言**。同一条记录里每个字段的角色不同：`*_original` / `*_text`
  保留印刷原样（不 NFKC、不改大小写、不改空格），`*_canonical` 才是归一化结果，
  `reasons` / `status` 是判定输出。落笔前把这句写下来，否则会为同一个行为返工两次
  （实测：先断言 `unit_original == "μM"`，而契约是 `uM` / `µM` 原样保留、只有
  `unit_canonical` 归一）。
- 输入要覆盖同一事实的多种写法（Unicode 变体 `μ`/`µ`/`u`、空格、`(n=3)` 之类尾注），
  以及必须**不**被改动的反例（`5 of 10`、无单位的裸数字）；一条测试覆盖这几面，
  比四条同义单测更能表达契约。期望值写成推导（原值 × 1000）而不是抄魔法数。
- 命名 `test_<behavior>_<scenario>`；先在旧代码上失败，把失败断言原文记下来。
- 不断言实现细节或调用顺序；既有测试能覆盖就扩它，不新增同义测试。

## 4. 性能实验（只有需要证明时才做）

- 工具：`uv run python scripts/bench_extract.py [--pdfs …] [--repeats N] [--out <json>] [--compare <baseline.json>]`；
  退出码 0 = 各次指纹逐字节一致。
- 噪声地板（同码两次重复实测）：wall ±2%，单项最高 +12.8%。单项 <13% 的差异**不算**收益。
- 验收三条件全中才算通过：中位数明显下降 + `fingerprint_sha256` 不变 + 至少 2 次重复。
- 指纹变了先判断方向：designation/标签读得更准可以接受，丢标签/丢结构不行。
- 记录：`--out` 的 json + 一段 `docs/qa/<topic>-<YYYYMMDD>.md`（语料、repeats、GPU 状态、基线文件、结论）。

## 5. 重抽取 / 重跑决策

| 动作 | 何时用 | 代价 |
|---|---|---|
| `reingest_document` | 代码或规则变了，且缺陷只能在新输出上证明 | 清空并重跑 Extract→Markdown→Patent，重铸 measurement id |
| `submit_extraction` | 文档还没有证据时 | 已有证据时失败关闭（证据不可变） |
| `submit_patent_analysis` | 只改了 Patent 逻辑 | 只重算 facts 与归属 |
| `run_control retry` | 节点是被取消/失败，不是被改坏 | 只重排队该 run 的节点 |

不允许重跑：只为改名；只为刷新时间；工作树里有他人未提交改动而未确认时。
重跑后的验证：`query_activities` 的 `attributed/total` 与 `unattributed_by_reason`、
`verify_structures` 的印刷质量差、目标读数是否存在且 `value_canonical` 正确。

## 6. 汇报契约

- 报实际执行的验证范围与原样数字（例如 `uv run pytest tests/unit/pipeline -q → 220 passed`），
  不引用记忆里的旧数字。
- 观察与解释分开写；拿不到的值写「不可用」，不补常识。
- 数字带参照系：基线、噪声地板、样本量。

## 7. 存档放哪里（避免重复线索）

- 跨会话偏好或规则 → `memory`（同一件事只写一条；流程类经验不写 memory）。
- 进行中的线索、待办、设计决策 → `work_state`：**一个主题一条**，后续进展追加 detail，完成即 `close`。
- 可复用的操作流程 → `docs/skills/<name>/SKILL.md`（本文件即此类）。
- 一次性实验的完整数据与结论 → `docs/qa/<topic>-<date>.md` 与 `.tmp` 里的 json。
- 已定的架构事实、当前待办摘要 → `TODO/INDEX.md`（已压缩，只留结论与链接）。
