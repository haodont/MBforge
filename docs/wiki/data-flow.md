# 数据流拓扑（当前实现）

本文记录 **2026-12-01** 时点的实际调用与数据传递关系，供改动 pipeline、存储或
capability 时对照。入口事实以代码为准；历史方案见 `docs/plan-*.md`，不在此重复。

范围：导入 → 队列 → Extract → Markdown → Patent → 读取面（HTTP / capability）。
不包含前端组件内部状态、模型权重下载细节和 pi CLI 的会话存储。

---

## 1. 权威与派生

| 数据 | 权威存储 | 派生/投影 |
| --- | --- | --- |
| 文档登记、状态 | SQL `documents` | 工作区列表、`report.json` |
| 页面与分子证据 | SQL `source_evidence` | `molecule_detections` 位置镜像、crop 文件 |
| 标签锚点/页几何 | SQL `label_anchor` / `page_geometry` | 内存中的关联查询 |
| 活性读数 | SQL `measurements` | `patent_analysis_state.payload`、`patent_facts.json` |
| 读数归属 | SQL `measurement_attribution` | 读数查询里的 `attribution_*` 字段 |
| Patent 事实 | SQL `patent_analysis_state` | `storage/{doc_id}/patent_facts.json` |
| 运行统计 | `storage/{doc_id}/report.json` | 队列/诊断接口的聚合 |
| 可读文档 | `storage/{doc_id}/document.md` | markdown 读取接口 |

规则：**SQL 是唯一证据源**；文件是投影或运行产物，读取时以 SQL 快照优先，
投影缺失/落后时再修复。

---

## 2. 系统拓扑

```mermaid
flowchart TB
    subgraph surfaces[入口与展示]
        UI["React workbench<br/>只读页面"]
        CLI["pi CLI agent"]
    end

    subgraph http[api/http]
        READ["读路由<br/>library / pipeline / molecule<br/>chem / pdf / review / docs / diagnostics"]
        CAP["/api/v1/capabilities<br/>manifest + invoke"]
    end

    subgraph service[service]
        UC["use_cases<br/>文档 / 分子 / 读数 / 审查"]
        REG["capability registry<br/>模式校验 + 参数/输出类型"]
        PIPE["pipeline runtime<br/>runner / stages / composition"]
    end

    subgraph ports[ports]
        REPO["repositories<br/>SQLite + 文件"]
        RT["runtime<br/>queue / worker / models / process"]
    end

    subgraph infra[server + db]
        DB[("library.db")]
        FILES["storage/{doc_id}<br/>PDF / crops / md / facts / report"]
        MODELS["ResourceManager<br/>模型缓存与门禁"]
        WORKER["ingest worker<br/>claim / heartbeat / finalize"]
    end

    UI -->|GET| READ
    CLI -->|POST 带 token| CAP
    READ --> UC
    CAP --> REG --> UC
    UC --> REPO
    UC --> RT
    PIPE --> REPO
    WORKER --> RT
    WORKER --> PIPE
    RT --> MODELS
    REPO --> DB
    REPO --> FILES
    PIPE --> DB
    PIPE --> FILES
```

- 浏览器只发 GET；所有写操作（导入、重跑、审查决定、归因、结构提升）都经
  capability。HTTP 的 capability 适配器只做库根解析、token 校验和序列化。
- 读路由与 capability 共用 `service/use_cases`；两者不各写一套 SQL。

---

## 3. 写入工作流

```mermaid
flowchart LR
    IMP["import_pdf capability"] --> ADD["LibraryStore.add_document<br/>注册 documents 行 + 源 PDF"]
    ADD --> AUTO{"auto_enqueue?"}
    AUTO -->|是| ENQ["ingest.enqueue<br/>create job"]
    AUTO -->|否| PEND["documents.status = pending"]
    ENQ --> Q[("jobs<br/>每篇文档一个 processing job")]
    Q --> GATE{"model gate<br/>必需模型就绪?"}
    GATE -->|否| WAIT["保持 pending<br/>下一轮轮询"]
    GATE -->|是| CLAIM["worker claim<br/>job.status=processing"]
    CLAIM --> RUN["run_pipeline(stage)<br/>同一线程顺序跑 stage suffix"]
    RUN --> EXT["Extract"]
    RUN --> MD["Markdown"]
    RUN --> PAT["Patent"]
    EXT --> NEXT["jobs.stage = 下一阶段"]
    MD --> NEXT
    PAT --> FIN["jobs.status = finalizing"]
    FIN --> REPORT["write_merged_report<br/>+ promote_staging"]
    REPORT --> READY["jobs.status = done<br/>documents.status = ready/extracted"]
    RUN -->|失败/取消| FAIL["jobs.status = failed/cancelled<br/>documents.status = error/pending"]
```

一个 **job** 是一代文档处理；`jobs.start_stage` 选择要执行的阶段后缀，
`jobs.stage` 是当前进度，`jobs.id` 是 fencing token。worker 在同一个线程里
顺序执行整条后缀，阶段之间不共享队列节点，状态落在 SQL 或 staging 中。

### 3.1 阶段契约

| 阶段 | 读取 | 主要工作 | 写入 | 给下游留下 |
| --- | --- | --- | --- | --- |
| **Extract** | 源 PDF；Hiro-Layout、RapidOCR、OpenCV 表格线/OCR 行、MolDet、MolParser | 布局/文本/表格与分子识别并发；标签归属；证据铸造；结构角色分类 | `source_evidence`、`label_anchor`、`page_geometry`；`molecules` + `molecule_detections`（`structure_role=complete`）；`crops/`（先写 `.staging/`）；文档描述字段 | SQL 证据行；`ctx.extracted`、`ctx.candidates` |
| **Markdown** | SQL `source_evidence`；重建的 candidates/pages | 从证据组装可读文档，插入 E-SMILES 块 | `storage/{doc_id}/document.md` | 可读文档 |
| **Patent** | SQL `source_evidence`；`ctx.candidates`；页 PDF（仅在结构恢复时） | 分节、条目、实施例、测定方法、表征、读数提取、表内结构绑定、质量仲裁、关联、审查问题 | `patent_analysis_state`（payload + 派生行）；`measurements`、`measurement_attribution`；`molecules`/`molecule_detections`（可关联子集）；`review_items`；`patent_facts.json` | 事实快照 + 读数 + 审查队列 |
| **job 收尾** | staging 中的 stage summary | 合并报告、提升 crop | `report.json`；`crops/`；`documents.status` | 工作区可见状态 |

关键阶段函数：

- Extract：`service/pipeline/stages/extract_stage.py::ExtractStage.execute`
- Markdown：`service/pipeline/stages/markdown_stage.py::MarkdownStage.execute`
- Patent：`service/pipeline/stages/patent_stage.py::PatentStage.execute` 与 `_extract`
- 收尾：`server/ingest/worker.py::_run_pipeline_sync` → `_write_final_report`

---

## 4. 阶段间数据传递

### 4.1 通过 SQL（跨节点主通道）

- `SourceEvidence`：`evidence_id` 由 location 派生（doc/page/rounded bbox），因此
  重识别同一区域得到同一 id；payload 可刷新，但一个批次不能丢弃已有 id。
- `molecules` + `molecule_detections`：结构行 + 每页检测位置；`evidence_id` 把
  检测行指回 `source_evidence`。Extract 写 concrete 结构，Patent 只重写有读数
  归属的候选。
- `label_anchor` / `page_geometry`：打印 designation 的锚点索引与页框，供关联
  查询；不再从内存重建。
- `measurements` / `measurement_attribution`：读数与 0..n 个归属；重跑整篇替换，
  human/agent 归属在读数 id 复现时保留。
- `patent_analysis_state`：每文档一行权威快照（payload、revision、证据签名）；
  `patent_facts.json` 是它的可重建投影。

### 4.2 通过运行上下文（同一节点内）

`PipelineContext` 只在一次 `run_pipeline(stage)` 内存在：

- Extract：`extracted`（页面/区域/文本）、`candidates`、`molecule_stats`、
  `source_evidence_count`。
- Markdown/Patent：非根本阶段由
  `service/pipeline/artifacts/hydration.py::hydrate_context_from_evidence` 从 SQL
  重建 `document_evidence`、`candidates`；Markdown 额外需要 `extracted.pages`，
  Patent 不需要（`StageExecutor.needs_pages = False`）。

### 4.3 通过文件

| 路径 | 写入者 | 读取者 |
| --- | --- | --- |
| `storage/{doc_id}/{file_name}` | 导入 | 所有阶段、PDF 读路由 |
| `storage/{doc_id}/.staging/crops/` | Extract | 成功收尾时提升到 `crops/` |
| `storage/{doc_id}/crops/` | 收尾提升 | 分子/证据图像接口 |
| `storage/{doc_id}/document.md` | Markdown | markdown 读路由、`document_read` |
| `storage/{doc_id}/patent_facts.json` | Patent 发布 | facts 读路由/工具；SQL 快照优先 |
| `storage/{doc_id}/report.json` | attempt 收尾 | 文档页/诊断 |
| `.staging/stage-*.json` | 各阶段/runner | checkpoint、重试、report 合并 |

---

## 5. 读取面

```mermaid
flowchart LR
    FE["frontend<br/>React Query hooks"] --> GET["GET /api/v1/..."]
    GET --> UC1["use_cases：library / molecule / activity / review / queue"]
    UC1 --> R1["repositories"]
    AG["agent tool"] --> CAPX["POST /capabilities/{name}"]
    CAPX --> UC2["同一 use_cases + 专用能力模块"]
    UC2 --> R2["repositories / runtime"]
    R1 --> DB[(SQLite)]
    R2 --> DB
    R2 --> FS["storage/ 投影"]
```

- 读路径没有 write API；`tests/unit/test_routers_smoke.py` 断言没有
  PUT/PATCH/DELETE，且被移除的写路径保持不存在。
- PDF 只有一个字节入口：`POST /api/v1/library/documents/import`（工作区按钮，
  multipart）与 agent 的 `import_pdf` capability 共用
  `service/use_cases/documents/importing.py`；SAR 路由只读
  （`GET /api/v1/sar/{doc_id}/status|csv`）。
- Patent facts 读取统一走 `service/use_cases/documents/patent_facts.py` 的
  committed-snapshot reader；观测到的 `current/pending/legacy` 状态不写回 payload。
- 证据引用：frontend 通过 `GET /api/v1/library/evidence/{evidence_id}` 解析
  文档、页和 bbox；agent 使用 `[[ev:...]]` 句柄，不手写 URL。
- 活动读模型以 `measurements` + `measurement_attribution` 为准；
  `query_activities` 与 `analyze_series` 走同一读数表，不读 `patent_facts.json`。

---

## 6. 横切约束

- **模型门禁**：`service/use_cases/pipeline/model_gate.py::evaluate_model_gate`
  在 worker claim 前探测 `REQUIRED_PIPELINE_MODEL_IDS`；缺模型只阻止领取，不阻止
  入队。
- **取消**：`PipelineQueue` 节点持有 `task_id`；runner 在每个阶段/循环检查
  `default_registry`，取消后节点 `cancelled`，文档回 `pending`。
- **重试**：staging 保留 checkpoint；只有「尚无任何成功 stage」的失败/取消才清理
  staging，已有成功节点时保留供重试。
- **状态**：`ingest_queue` 是运行状态的权威；`documents.status` 是可见性投影，
  由 `begin_attempt`、`fail_cascade`、`finalize_attempt` 和 worker 的取消路径写入。
- **ID**：`evidence_id` 由几何位置派生；`measurement_id` 由 doc/page/metric/raw
  value/row label 派生；`attribution_id` 由 `(measurement_id, mol_id, method)` 派生。

---

## 7. 冗余与可简化点（按影响排序）

执行状态见 `TODO/data-flow-optimization.md`（R1/R4/R5 已处理）。

| # | 现象 | 代码位置 | 判断 | 建议 |
| --- | --- | --- | --- | --- |
| R1 | 一次运行内 candidates 被重建三次 | Extract `extract_stage.py` 构造；Markdown/Patent 由 `hydration.py::hydrate_context_from_evidence` 各构造一次 | 真正的重复计算（RDKit 规范化/纠错 + 证据 join） | 把规范化候选写成 staging 快照或在 `molecules` 中保留 pending 结构，后续节点直接加载；需权衡“SQL 唯一证据源”约束 |
| R2 | `[MOL:n]` 表内结构身份有两套解析 | Extract：`artifacts/table_molecule_cells.py::resolve_table_molecule_tokens` 把 token 替换成打印标签；Patent：`patent/table_structure_cells.py::bind_table_rows` + `patent_stage._bind_table_structure_cells` 再按 bbox/顺序映射 | 互补的 fallback 链，但同一语义两套规则 | 明确“先标签、后几何”的单一契约；把 token→(label, mol_id) 的解析收口到一个模块，Extract 只写结果 |
| R3 | 标签归属两套几何算法 | `detection/label_assignment.py::assign_labels`（crop 读数，置信度+约定+竞争）与 `detection/text_label_assignment.py::assign_text_labels`（页面文本，头/尾带+贪心） | 算法不同、目标相同；共享原语已抽取，但竞争/消歧规则仍双份 | 以 `assign_labels` 的约定+竞争为核心，文本读数转为带 source 的 `LabelRead`；保留 caption/拼写规则在外围 |
| R4 | Patent 在 hydration 之后仍有 `load_detections` 回退，重新从同一证据构造 candidates | `stages/patent_stage.py::_extract`（`ctx.candidates` 为空时）与 `hydration.py::load_detections` | 正常路径下不可达；仅空候选时触发 | 若确认 hydration 必然填充，删除回退；否则保留并注释触发条件 |
| R5 | 两个近似的分子证据查询 | `db/molecules/evidence.py::list_molecule_evidence` 与 `evidence_for_molecules`；调用方 `use_cases/molecule/queries.py`、`recorrection.py` | 同一 join 的两种参数形态 | 合并为一个带可选 `mol_ids`/`canonicals` 的查询，保留两个薄包装或直接迁移调用方 |
| R6 | `molecules`/`molecule_detections` 在一次运行内被两个阶段写 | Extract：`persist/molecules.py::persist_molecule_candidates`（complete 结构）；Patent：`patent_analysis_store.commit` → `molecule_candidates.persist_candidates_in_transaction`（有读数的子集） | 职责不同但有重复 upsert/FTS/fingerprint 开销 | 记录“Extract 拥有结构全集，Patent 只补可关联子集”；若性能成为问题，Patent 只写归属、不重写分子行 |
| R7 | 读数存在三份表示 | `measurements` 表；`patent_analysis_state.payload.measurements`；`patent_facts.json.measurements` | 权威 + 快照 + 投影（有意） | 读取侧固定优先级：活动查询读表，事实查询读快照；避免新增第四条读路径 |
| R8 | 文档状态有两套 | `ingest_queue.status`（含 attempt/stage）与 `documents.status` | 派生投影，非并行权威 | 保持 queue 权威；所有文档状态写入集中到 worker/queue 的终态函数 |
| R9 | 分子位置有两套读模型 | 规范 `source_evidence`（molecule kind）与 `molecule_detections` 镜像；`_EVIDENCE_COLUMNS` 从后者投影 | 有意：位置表服务 API/关联，规范表服务证据 | 以 `evidence_id` 为唯一 join key；不要让两表各自生成 ID |
| R10 | 队列/运行的“runs”视图由 queue 节点分组 | `server/ingest/queue.py::list_runs`、`service/capabilities/read.py` 的 `runs` | 视图而非存储重复 | 保持单一分组实现，读侧不要另算 attempt 状态 |
| R11 | 仓库实现用 `BoundStore` 动态绑定 store 模块 | `db/sqlite/repositories.py` | 适配层，不产生数据流分叉 | 协议仍是唯一类型边界；若要完全显式，可逐域实现类 |
| R12 | Markdown 直接写 canonical `document.md`，不等整次 attempt 成功 | `stages/markdown_stage.py` 写 `LibraryLayout.document_md`；staging 只提升 crops | 一致性风险：Patent 失败时磁盘上可能是新 MD + 旧 facts | 若要求 attempt 原子可见，应把 MD 写入 staging，和 crops 一起在收尾提升 |

**结论**：主流程没有第二条写路径；真正的冗余集中在 R1（重复构造候选）、R2/R3
（同一几何/身份决策的两套实现）和 R5（近似证据查询）。R6–R12 属于“权威 vs
投影/写入时机”的设计重复或一致性风险，应保留权威但固定读取优先级与提交时机。

---

## 8. 变更检查清单

改 pipeline / 存储 / capability 时至少确认：

1. 新数据是否落在上表的权威存储；文件是否只是可重建投影。
2. 跨阶段数据是否只通过 SQL 或 staging 传递，没有依赖进程内残留。
3. 新读路径是否复用 `use_cases`，没有直接开第二条 SQL。
4. 阶段失败/取消是否保持 staging 与文档状态的一致性。
5. 关联/读数写入是否仍保持 `human > agent > rule` 的优先级。
