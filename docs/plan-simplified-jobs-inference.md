# 简化 job 模型 + 全局推理服务

状态：**Phase 1–4 已落地（2026-12-02）**。Phase 2 的 MolDet/MolParser 合批、
Phase 3 的 `jobs`/`job_logs` 数据模型、Phase 4 的单 backend 控制面均已进入生产路径。
日期：2026-12-01
范围：`Extract → Markdown → Patent` 的本地单用户形态；不改变模型权重、证据语义和
Patent 确定性规则。

## 1. 目标

把当前“每 stage 一行队列 + 依赖表 + attempt + 进程注册表 + 多线程池”的结构，收敛成：

1. **一篇文档的一次处理 = 一个 job 行**；stage 是可观察的进度字段，不是独立的队列节点。
2. **一个 queue worker loop + 一个 pipeline 线程池**；不再维护 `TaskPool` 三池注册表。
3. **一个进程级推理服务**：模型实例只加载一次，pipeline 线程提交请求，服务负责
   排队、跨文档合批、背压、取消和指标。
4. **一个 backend 进程 + 一个 pid/port 记录**；reload supervisor、`procs/` 目录、
   reaper 和角色心跳只在确有多 backend 需求时保留。

目标不是“更多并发”，而是让并发、持久状态和模型调用各自只有一个明确的所有者。

## 2. 当前问题（作为设计输入）

- `ingest_queue` 每个 `(doc_id, stage)` 一行，`ingest_stage_deps` 存依赖；为了复用行，
  又引入 `documents.attempt`、每行 `attempt`、`advance_dependents`、`fail_cascade`、
  `all_stages_done`、`attempts_ready_to_finalize`。三阶段线性流程承担了 DAG 引擎的成本。
- `documents.status` 与队列行状态是两套写入路径；finalize/report/promote 的崩溃窗口
  需要额外恢复逻辑。
- 模型实例**已经**是进程单例（MolDet `get_moldet()`、MolParser `_MODEL`、
  RapidOCR 单例），但调用分散在 pipeline 线程里：
  - MolParser 每篇文档内批量最多 64 个 crop，`_INFER_LOCK` 串行；
  - 标签 OCR 每个 crop 一次，torch 引擎全局锁串行；
  - 页面文本 OCR 每页一次，`_engine_lock` 串行；
  - 不同文档之间没有合批，只有线程间等待锁。
- `TaskPool` 的 PIPELINE/SYNC/OCR 三池和 queue worker 的 admission 是两套并发视图。
- `procs/*.json`、`queue.lock`、reaper、角色心跳承担了本可由单进程 lifecycle 解决的
  进程治理。

## 3. 目标拓扑

```mermaid
flowchart TB
  CLI["pi CLI / Node"] -->|离线时启动| APP["backend 进程 P"]
  APP --> EV["FastAPI event loop"]
  APP --> WK["queue worker loop<br/>每个 library 一个"]
  APP --> PE["pipeline executor<br/>max_concurrency"]
  APP --> PID["backend.json<br/>pid / port / started_at"]
  WK --> DB[("SQLite<br/>documents / jobs / job_logs")]
  WK --> PE
  PE --> JOB["run_job(job_id)<br/>Extract -> Markdown -> Patent"]
  JOB --> INF["InferenceService<br/>进程级单例"]
  INF --> QD["MolDet 队列 / batch"]
  INF --> QM["MolParser 队列 / batch"]
  INF --> QO["OCR 队列 / batch"]
  QD --> GPU[("GPU / 模型单例")]
  QM --> GPU
  QO --> GPU
  JOB --> STG["storage/{doc_id}/.staging"]
  JOB --> SQL[("source_evidence")]
```

控制面只有：backend 进程、`backend.json`、一个可选的 library lock。
数据面只有：`documents`、`jobs`、`job_logs`、SQL evidence、staging/report。
执行面只有：queue worker loop、pipeline executor、InferenceService。

## 4. 数据模型

```sql
documents (
  doc_id          TEXT PRIMARY KEY,
  file_name       TEXT NOT NULL UNIQUE,
  title           TEXT NOT NULL DEFAULT '',
  page_count      INTEGER NOT NULL DEFAULT 0,
  status          TEXT NOT NULL,          -- registered/pending/processing/finalizing/ready/extracted/error
  current_job_id  TEXT,
  created_at      TEXT NOT NULL
);

jobs (
  id              TEXT PRIMARY KEY,       -- 这次处理的代际 / fencing token
  doc_id          TEXT NOT NULL,
  start_stage     TEXT NOT NULL,          -- extract | markdown | patent
  stage           TEXT NOT NULL,          -- 当前或最后执行的 stage
  status          TEXT NOT NULL,          -- pending|processing|finalizing|done|failed|cancelled
  error           TEXT,
  locked_at       TEXT,
  heartbeat_at    TEXT,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

CREATE UNIQUE INDEX jobs_one_live_per_doc
  ON jobs(doc_id)
  WHERE status IN ('pending', 'processing', 'finalizing');

job_logs (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id          TEXT NOT NULL,
  stage           TEXT,
  level           TEXT DEFAULT 'info',
  message         TEXT,
  ts_ms           INTEGER
);
```

不变量：

- 一个文档最多一个 `pending/processing/finalizing` 的 job，由 partial unique index 保证。
- `jobs.id` 是唯一代际；**没有 `attempt` 列**。重试或重导创建新 job，旧 job 保留终态。
- `start_stage` 决定本次从哪一阶段开始；`stage` 是当前进度。
- 新 job 的创建、旧 live job 的取消、`documents.current_job_id` 的更新在同一个事务里。
- `documents.status` 是投影缓存，只允许一个 `_publish_transition()` 写；`jobs` 是运行态
  的唯一真相。若 Phase 3 评估成本低，可改为读时从 `jobs` 派生并删除该列。
- 所有 job 更新都带 `WHERE id = ? AND status = 'processing'`（finalizing 另带 status），
  旧线程无法写入新 job。

### 与当前模型的对照

| 当前 | 目标 |
|---|---|
| `ingest_queue` 每 stage 一行 | `jobs` 每文档一次一行 |
| `ingest_stage_deps` + `advance_dependents` | `STAGES = ("extract","markdown","patent")` |
| `documents.attempt` + 行上 `attempt` | `jobs.id` |
| `blocked` 状态 | 不存在；stage 串行 |
| `attempts_ready_to_finalize` | 启动重置 `processing` + 重试 `finalizing` |
| `procs/*.json` + reaper + 角色心跳 | `backend.json` + PID/端口检查；可选一个 library lock |
| `TaskPool` 三池 | 一个 pipeline executor + `asyncio.to_thread` |

## 5. 全局推理服务

### 5.1 形态

**进程内服务，不是独立进程。** 模型已经是进程单例；再拆一个 OS 进程会重复 CUDA
context、复制模型权重或引入图像 IPC，对本地单用户没有收益。这里的“全局”指
**每个 pipeline 线程不再直接调用模型，而是共用同一个 scheduler**。

建议位置：

- `foundation/inference/service.py`：scheduler、队列、batch、取消、指标；
- `foundation/inference/contracts.py`：请求/结果类型（numpy/PIL 属于 foundation 可接受依赖）；
- `service/ports/inference.py`：pipeline 使用的 protocol；
- `server/runtime_provider.py`：构造一个进程级实例并挂到 runtime。

pipeline stage 只依赖 port，不直接 import `moldet`/`molparser`/OCR 后端。

### 5.2 请求模型

```python
@dataclass(frozen=True)
class InferenceRequest:
    job_id: str
    stage: str
    kind: ModelKind          # LAYOUT | MOLDET | MOLPARSER | PAGE_TEXT | TABLE | CROP_LABEL
    items: tuple[Item, ...]  # 页、ROI、crop 或 (page, boxes)
    priority: int = 0

@dataclass(frozen=True)
class InferenceResult:
    items: tuple[ItemResult, ...]
    error: str | None = None
```

- `submit(request)` 同步等待结果（pipeline 线程本来就是同步执行）；服务内部用
  `Future`/`queue.Queue` 调度，不阻塞 event loop。
- 请求带 `job_id`：job 取消后，队列中尚未开始的请求直接丢弃；in-flight 结果返回后
  由调用方忽略。
- 错误按 item 返回；模型加载失败走现有 `load_guard`，不让整个 job 崩在随机 crop 上。

### 5.3 调度与合批

按模型族维护队列；初始实现每个模型一个调度线程/worker，GPU 调用由进程级 gate 串行
（与现有锁等价），避免多模型同时抢显存。测量后再决定是否允许模型间重叠。

| 模型 | 批量单位 | 初始上限 | 说明 |
|---|---|---|---|
| MolDet | 页面 / ROI 图像 | `moldet.detection_batch_size`，现有默认 0/自动 | `detect_batch` 已支持列表 |
| MolParser | crop | `moldet.molparser_batch_size` = 64 | 跨请求 flatten 后切批 |
| 页面文本 RapidOCR | 页 | 1 | 后端目前无 batch API，先集中排队 |
| 表格 SLANet | table crop | 1 | 先集中排队，不承诺批量 |
| 标签 RapidOCR | crop | 1 | 先集中排队；批量需另测 |

合批规则：

- 同一 `kind` 的 queued items 合并；`max_batch_size` 和 `max_wait_ms` 双阈值。
- 满批立即发；不足批最多等 `max_wait_ms`，避免为了 batch 增加明显延迟。
- 跨文档合批只对 MolDet/MolParser 开放；OCR 先保持每次调用语义，避免改变结果。
- 每个请求的结果按 item 顺序拆回；异常按 item 标记，不污染同一批的其他请求。
- `AppConfig.inference` 新增：`max_batch_size`、`max_wait_ms`、`max_inflight_items`、
  `workers`（按模型可选）。默认值由 `scripts/bench_extract.py` 测得，不在代码里写死。

### 5.4 背压与并发

- pipeline executor 的 `max_concurrency` 仍保留，作为 job 级 admission。
- inference 队列有界：达到 `max_inflight_items` 时 `submit()` 阻塞；pipeline 线程被
  反压，生产者不会再生成页面/crop。
- 不在 inference 服务里无限堆 future；`max_inflight_items` 同时限制页面位图/crop
  的驻留量。
- OCR 池不再单独存在；标签 OCR 作为 `InferenceService` 的一个请求类型，统一排队。
  若后续证明独立的 CPU OCR 并行有收益，再开单独 worker。

### 5.5 指标

每个模型记录：队列深度、当前 batch 大小、等待 ms、推理 ms、失败数、取消数。
`get_worker_status` / 日志暴露这些值，`scripts/bench_extract.py` 保存快照。
没有这些数据，不允许以“batching 更快”为由合并。

## 6. 数据流模拟

### 6.1 成功

| 时刻 | documents | jobs | 推理/产物 |
|---|---|---|---|
| 入队 | `pending / j1` | `j1: start=extract, stage=extract, pending` | — |
| claim | 不变 | `j1: processing, locked_at=...` | — |
| Extract | 不变 | `j1.stage=markdown` | Layout/MolDet/MolParser/OCR 请求进入 InferenceService；evidence 写入 |
| Markdown | 不变 | `j1.stage=patent` | `document.md` |
| Patent | `finalizing / j1` | `j1: finalizing` | facts/associations；报告待写 |
| 完成 | `ready / j1` | `j1: done` | `report.json`、crops promote |

一个 job 在同一个 pipeline 线程里依次跑三个 stage；跨文档的推理请求在
InferenceService 里合批。

### 6.2 失败 / 重试

- patent 失败：`j1: failed/patent`，`documents.status=error`；没有下游行，不需要 cascade。
- 重试：创建 `j2`，`start_stage=patent`，旧 `j1` 保持 failed；完成的 evidence/产物复用。
- 重新导入：创建 `j3`，`start_stage=extract`，清空 `.staging`；旧 job 保留。
- 取消：`jobs.status=cancelled`，`documents.status=pending`；旧线程的 job_id 更新失败。

### 6.3 崩溃恢复

- 启动时把所有 `processing` 的 job 重置为 `pending`（单 backend；多 backend 用
  `heartbeat_at` lease）。
- `finalizing` 的 job 重新执行 report/promote/finalize；report/promote 必须幂等。
- 旧 job 不删除，便于排查；定期清理已终态且超过保留期的 job/log。

## 7. 实施阶段

### Phase 0：基线与指标（不改生产行为）

- 用 `scripts/bench_extract.py` 记录当前 wall、各模型 ms、batch、队列等待、VRAM。
- 给现有 MolParser/MolDet/OCR 调用加计数与 batch 大小日志。
- 固定验收语料和指纹；后续每个 Phase 都对比。

### Phase 1：InferenceService facade（不合批）

**状态：已落地（2026-12-01）。**
- `foundation/inference/service.py` 提供进程级 `InferenceService` 和计数代理；
  `runtime_provider.py` 安装代理，`RuntimeProvider.inference` 暴露 facade。
- `ocr_label_reader.get_label_reader().read()` 走 facade；`structure_recovery` 和
  `family` 的直接 foundation 调用已改回 `get_runtime()`。
- 仍存在的 Phase 2 缺口（见 ModelCallAudit）：`table_slanet` 内部的 page_text 直调、
  `drawing_labels` 的 designation ONNX reader、prewarm/shutdown 生命周期调用，以及
  `get_hiro()/get_moldet()` 返回原始 detector 的句柄。它们不影响当前 facade 的
  计数/所有权，但在合批/GPU gate 前必须处理。

Phase 1 只做统一入口和计数，不做队列、调度或合批；`InferenceRequest`/scheduler
属于 Phase 2。

### Phase 2：跨文档合批

**状态：已落地（2026-12-01）。**
- `InferenceService` 为 MolParser/MolDet 各维护一个有界合批队列；同 kind、同 kwargs
  的请求按 item 合并，满批立即发，不足批最多等 `max_wait_ms`。
- 单 item 走 backend 的单数方法（MolParser `predict`、MolDet `detect_molecules`），
  所以 batch-size 1 的数值路径与合批前一致；多 item 才走 `predict_batch` /
  `detect_molecules_batch`。
- `InferenceConfig`：`enabled`、`max_batch_size`、`max_wait_ms`、
  `max_inflight_items`；`max_inflight_items` 同时是背压上限。
- `metrics()` 暴露队列深度、批次大小、等待/推理耗时、失败和取消数。
- `table_slanet` 的页文本 OCR 与 `drawing_labels` 的 designation reader 已收回
  facade；`prewarm`/`shutdown` 原生 backend 调用和原始 `get_hiro()/get_moldet()`
  句柄仍是已知缺口。
- 验收：`scripts/bench_extract.py` 的 `deterministic: true` 尚未在本轮运行；
  合批收益需按 >13% 噪声地板实测后再决定是否调大上限。

### Phase 3：job 模型简化

**状态：已落地（2026-12-01）。**
- 新 schema：`jobs`、`job_logs`；`documents.current_job_id`；删除 `ingest_queue`、
  `ingest_stage_deps`、`documents.attempt`（队列是 disposable runtime state，直接重建）。
- worker 改为 claim job → `run_job` 顺序执行 `STAGES`；删除 `advance_dependents`、
  `fail_cascade`、`all_stages_done`、`attempts_ready_to_finalize`。
- finalization：`finalizing` → report → promote → `done`；启动重试。
- API/SSE/agent：`runs`/`run_control` 以 `job_id` 标识；queue UI 读 job 行；
  `job_logs` 替换 `ingest_logs`（或保留表名、换列）。
- 前端/agent 同步更新；旧队列数据不迁移。
- 验收：
  - 一个文档只有一个 live job（partial index 测试）；
  - 重试/重导/取消的 job_id fencing；
  - 启动恢复 `processing`/`finalizing`；
  - Markdown/Patent 产物与当前一致；
  - 现有 queue worker/能力/前端/agent 测试更新并通过。

### Phase 4：控制面清理

**状态：已落地（2026-12-02）。**
- `procs/`、`ProcessRegistry`、`discovery`、`reaper`、角色心跳和孤儿自动回收已删除。
- backend 的启动时间通过 capability manifest 的 `started_at` 暴露；CLI 的
  `ensureFreshBackend` 用它判断 stale，并用 `backend.json` 的 pid/startedAt 作为
  自己的所有权记录。停止仍只针对记录中的 pid，缺失时回退到端口 listener。
- `queue.lock` 保留：一个 library 仍只允许一个队列 leader；锁元数据只用于报告，
  不再用于发现或杀死进程。
- `TaskPool` 从三池收缩为只有 OCR 池（crop-label OCR 仍需要异步池）；pipeline
  每个 job 直接用 `asyncio.to_thread`。`InferenceService` 负责模型合批和取消。
- 文档：`AGENTS.md`、`TODO/INDEX.md`、`docs/wiki/*`、README 目录树已同步。

> Phase 1/2 可以在 Phase 3 之前完成，风险更低：先换推理调用，再做数据迁移。
> Phase 2 的收益如果低于噪声地板，就停在 facade，不强行合批。

## 8. 验收与测试

### 推理服务

- 单元测试（fake model，不加载权重）：
  - 两个请求合批，结果按 item 拆回；
  - 满批/超时两个触发条件；
  - 队列满时 `submit` 阻塞，消费后恢复；
  - 取消 job 丢弃排队请求；
  - 单 item 异常不污染同批其他 item。
- 架构测试：pipeline stage 不直接 import 模型后端；只依赖 `InferencePort`。

### 队列/数据

- 一个文档只能有一个 live job；
- 旧 job 的线程更新不到新 job；
- retry 从 `start_stage` 开始，已完成产物复用；
- 崩溃后 `processing` 重置、`finalizing` 重试；
- report/promote 顺序与幂等。

### 端到端

```bash
uv run python scripts/bench_extract.py
uv run pytest tests/unit/infra tests/unit/pipeline tests/unit/services -q
npm --prefix agent run lint
npm --prefix agent run build
npm --prefix frontend run test
```

验收线：

- 非合批 Phase：指纹逐字节一致。
- 合批 Phase：`deterministic: true`，指纹一致；wall 或目标模型累计时间超过 13%
  噪声地板；无 OOM；队列等待在可接受范围。
- 数据模型 Phase：现有 evidence/Markdown/Patent 产物一致；前端/agent 合约测试通过。

## 9. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 合批改变数值/输出 | 以指纹为门槛；先按现有 batch size 合批；变化则回退 |
| 队列/批次死锁 | 有界队列、专用调度线程、超时、取消测试 |
| 显存峰值 | `max_batch_size` + `max_inflight_items`；先测再调 |
| 长尾延迟 | `max_wait_ms`；小批立即发；按 job/stage 观测 |
| 单 GPU 串行导致收益有限 | 先测 batch 利用率；没有收益就停在 facade |
| job 模型迁移破坏现有流程 | 队列 disposable；先做 facade；保留旧队列到 Phase 3 末尾 |
| `documents.status` 双写 | 只允许一个 `_publish_transition()`；或改为读时派生 |
| 多 backend/library 需求 | 保留一个 `queue.lock`；`procs`/reaper 已删除，CLI 以 `backend.json` 记录所有权 |
| 取消时线程仍写库 | 所有更新带 job_id + status 条件；取消测试 |

## 10. 非目标

- 不引入 Redis/Celery/RQ/消息队列；不引入独立推理进程。
- 不做多 GPU、分布式 worker、多租户。
- 不改变模型权重、OCR 引擎、Patent 规则或证据语义。
- 不保留每次 job 的完整 stage 历史；只保留 job 行和 `job_logs`。
- 不为旧队列数据写兼容迁移；SQLite 运行时状态直接重建。

## 11. 待决问题

1. 当前 MolParser 每篇文档通常已能填满 64 的 batch；跨文档合批是否真的有收益？
   先测 batch 利用率，再决定 Phase 2 是否实施。
2. OCR 检测/识别是否支持批量，以及批量是否改变输出？需要单独实验。
3. 一个 GPU gate + 每模型 worker，还是单一 GPU dispatcher？先简单串行，按指标再拆。
4. `documents.status` 保留投影缓存还是读时从 job 派生？Phase 3 根据前端查询成本决定。
5. 是否真的需要多 backend/多 library？目前保留 `queue.lock` 作为单 library 的
   leader 保险；如果确认不需要，可以再删除锁文件。
6. job 级 slot 会在一篇大文档的整个三阶段期间占用线程；是否需要“stage 间让出”？
   当前判断是不需要，先观察大文档的长尾。

## 12. 文件地图

```text
docs/plan-simplified-jobs-inference.md        本计划
src/mbforge/foundation/inference/service.py    新增：scheduler/batch/queue
src/mbforge/foundation/inference/contracts.py  新增：请求/结果类型
src/mbforge/service/ports/inference.py         新增：pipeline port
src/mbforge/server/runtime_provider.py         接线进程级实例
src/mbforge/service/pipeline/**                改为提交 InferenceRequest
src/mbforge/server/ingest/queue.py             改为 jobs DAO
src/mbforge/server/ingest/worker.py            claim job + run_job + 恢复
src/mbforge/db/sqlite/schema.py                jobs/job_logs；删除旧队列表
src/mbforge/api/http/pipeline/pipeline.py      job 列表/事件
frontend/src/api/http/ingest_queue.ts          job 合约
agent/src/runtime/runs.ts, workReconcile.ts    job_id 合约
tests/unit/infra/                              job/worker 测试
tests/unit/pipeline/                           inference facade/合批测试
```
