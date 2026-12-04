# Web-first Agent（单人本地）

> **Status (2026-12-02): the Python loop is now the production engine.** The
> Node relay and the pi child are no longer started: `server/agent_host/python_agent.py`
> serves `/api/v1/agent/*` from the backend process, and the turn loop lives in
> `service/agent/`. W3 (delete the terminal surface) is the remaining cleanup;
> the "W4 only when cloud" premise in §2/§9 is superseded by this decision.
>
> **Status (2026-11-30): W0 契约 + W1 宿主 + W2 对话面已落地（见 §16），W3 删 TUI 与 W4 云端未做。**
> 本文合并并取代 [plan-agent-web-chat.md](plan-agent-web-chat.md) 与本文早前版本
> （原 `plan-web-first-agent.md` 以「快速云端化 → 自建 Python loop」为主线，其
> 长期形态在本轮被降级为**触发式备选**，理由见 §2）。
> 目标读者：改 `agent/`、`frontend/` 的实现者。

## 0. 结论

**放弃 CLI，完全转向网页；保留 pi 作为引擎。**

```
后端 (uvicorn) ──spawn──▶ pi --mode rpc ◀──JSONL/stdio──▶ relay ◀──WS──▶ 浏览器
```

- 交互面只有一个：浏览器。`agent/src/ui/`（4,663 行）整体删除，TUI 消失。
- 引擎不动：capability、skills、eval fixtures、context policy 全部留在 `agent/`。
- Python 不碰 provider：`TODO/INDEX.md` 的 LLM ownership 规则**不改**。
- 日常可用时间从「4–6 周」压到「1–2 周」。

## 1. 先拆开两个被绑在一起的决策

上一版文档把「UI 形态」和「引擎/部署」写成了一个决策，导致为一个更小的需求付更大的账。
它们是独立的：

| 决策 | 选项 | 本项目结论 |
| --- | --- | --- |
| **UI 形态** | 终端 / 网页 | 网页（已定） |
| **引擎归属** | pi（Node）/ 自建 Python loop | **pi**，直到「一个进程服务多个用户」成为必须 |

检视上一版用来判定「必须自建 loop」的四条冲突，**全部只在云端/多用户前提下成立**：

| 上一版列出的冲突 | 单人本地下是否成立 |
| --- | --- |
| pi 的人机对话框阻塞进程 | 否。阻塞的只是你正看着的那个会话 |
| 会话真相在本地 JSONL | 否。单人下 `sessions/*.jsonl` 够用，且可直接 join |
| 两套运行时 | 否。本地两进程共存是现状，云端才变成跨服务 RPC |
| 凭据模型互斥 | 否。per-user 加密凭据是云端需求 |

反向代价同样只在云端成立：pi 的 prompt-cache 行为、47 个 provider 适配器的长尾、
LLM 流与新模型推理的**进程隔离**——这三项在单人本地下是纯收益，在云端化为维护负担。

## 2. 目标拓扑

```
        [浏览器：chat · PDF · 证据 · review · queue]
                     │  /api（含 WS/SSE）经 Vite 代理 → 后端 :18792
                     ▼
   ┌──────────────── FastAPI :18792 ──────────────┐
   │  /api/v1/*            既有只读 + 会话动作     │
   │  /api/v1/agent/*      新增：relay 的对外面    │
   │  service/capabilities/  （4,726 行，不动）     │
   │  server/ingest/        queue worker（不动）    │
   └──────────┬───────────────────────────────────┘
              │ 同源转发（SSE），relay 端口不经浏览器
              ▼
     agent/relay  ──stdio JSONL──▶  pi --mode rpc  ──▶ provider
                                    │
                              capability HTTP 环回
```

**为什么 relay 挂在后端而非浏览器直连**
浏览器只与本机已有的同源后端说话，不引入第二个端口、不引入 CORS、不需要
`linkGateway.ts` 那套 HMAC + Origin 白名单（该文件随之删除）。relay 单向转发
WebSocket/SSE，把浏览器的动作翻成 RPC 命令，把 RPC 事件翻成 §4 的契约。

**为什么不干脆让 FastAPI 直接开一个 pi 子进程并暴露裸 RPC**
裸 RPC 是 pi 的协议，不是产品协议；把 pi 字段（`sessionManager` 术语、`RpcSessionState`
形状）泄漏到前端会让 §4 的契约失去「引擎无关」性质。relay 只有一层薄转换。

**谁拥有 relay 生命周期**
`server/ingest` 之外新增一个受管子进程（与 queue worker 同级的生命周期管理）。
`uv run mbforge`（legacy 启动路径）→ 后端 → relay → `pi --mode rpc`，退出时逆序关闭。
今天没有 `mbforge serve` 子命令（`__main__.py` 只有 `doctor` 加 legacy 位置参数），把 `serve`
立成正式子命令是 W3 的活；relay 只在 `MBFORGE_AGENT_RELAY=on` 时随 lifespan 启停。
pi 进程崩溃 = relay 报告 `offline`，前端渲染明确的“引擎未运行 + 重启命令”，
不自动重启（避免掩盖崩溃原因）。

## 3. 为什么这条路径代价低

`agent/` 的扩展**已经天然 mode-aware**，RPC 模式不会崩：

| 证据 | 位置 |
| --- | --- |
| 侧栏控制器先判 mode 才用 `custom()` | `src/ui/sidePanelController.ts` |
| `ask` 有 `confirm`/`select`/`input` 回退分支 | `src/tools/ask.ts:449` |
| `ctx.ui.theme` 在 RPC 模式有 getter | pi `dist/modes/rpc/rpc-mode.js:204` |
| RPC 的 `hasUI === true`，对话框走 `extension_ui_request` 子协议 | `docs/rpc-extension-ui.md` |

`ctx.mode === "tui"` 之外的路径**已经被写过、被测过**，因为 `print`/`json` 模式一直存在。
`custom()` 在 RPC 返回 `undefined`，所以 `ui/` 里 42 列面板、sixel、footer 自动失效 ——
这正是我们要删的那部分。

RPC 已提供会话能力，不需自造：`prompt` / `steer` / `follow_up` / `abort` / `compact` /
`switch_session` / `fork` / `get_entries` / `get_tree` / `set_model` / `export_html`。

## 4. 事件契约（W0 的唯一交付物）

一份 schema，**两个引擎都能实现**。pi 是第一个实现者，Python loop（若将来需要）是第二个。
类型定义已落地：`src/mbforge/contracts/agent.py`，由
`tests/unit/architecture/test_agent_event_contract.py` 钉住 golden 样例与派生规则。

```jsonc
// → 前端订阅：一条流，服务端按 seq 单调推送。SSE 映射：id=seq、event=kind、data=整个对象。
// 每个事件都带 seq / ts / kind，下面只写 kind 与载荷字段。
{ "kind": "delta",             "message_id": "m-9", "channel": "text", "text": "我先读一下" }
{ "kind": "message_end",       "message_id": "m-9", "role": "assistant",
  "parts": [ { "type": "thinking", "text": "…" }, { "type": "text", "text": "…" },
             { "type": "evidence_ref", "evidence_id": "e7ab…" } ] }
{ "kind": "tool_call",         "call_id": "t-7", "tool": "query_activities",
  "args": { "doc_id": "31fc28463eaa", "metric": "IC50" } }
{ "kind": "tool_result",       "call_id": "t-7", "ok": true, "truncated": false,
  "duration_ms": 1430, "payload": { "data": {…}, "evidenceIndex": {"e7": "e7ab…"}, "file_name": "US2021….pdf" } }
{ "kind": "evidence_ref",      "evidence_id": "e7ab…" }
{ "kind": "goal",              "action": "begin", "goal_id": "g-2", "goal": {…} }
{ "kind": "queue_pending",     "steering": ["先看表 4"], "follow_up": ["再导出 SAR 表"] }
{ "kind": "compaction",        "status": "done", "reason": "threshold",
  "tokens_before": 150000, "tokens_after": 32000 }
{ "kind": "interrupt",         "interrupt_id": "i-3",
  "ui": { "method": "select", "title": "用哪一组对照", "options": ["…","…"], "timeout_ms": null } }
{ "kind": "interrupt_resolved","interrupt_id": "i-3", "value": "表 3 IC50", "cancelled": false }
{ "kind": "settled",           "turn_id": "turn-5", "aborted": false }
{ "kind": "error",             "code": "stream_error", "message": "…", "call_id": null }

// ← 前端动作（同源 POST）
{ "type": "prompt",    "text": "…", "attachments": [] }
{ "type": "steer",     "text": "…" }        // 中途改向，不打断当前 run
{ "type": "follow_up", "text": "…" }        // 当前 run 结束后追加
{ "type": "interrupt_response", "interrupt_id": "i-3", "answer": "…" }
{ "type": "abort" }
```

五条硬约束：

1. **不发 `card` 投影，也不抽取 id。** `tool_result.payload` 是 capability 自己的结构化结果
   （引擎侧 `result.details`，不是 `content[0].text` 里那段给模型看的 JSON 字符串），
   **relay 原样转发、不解读**；前端从 `payload` 里取 id，再用现有 `api/query/hooks`（9 个 hook）+
   `DataTable` / `MoleculeLibrary` / `PdfCanvas` 水合。业务展示知识只在前端一处。
   曾考虑让 capability 在输出模型上声明 `refs`，使抽取发生在拥有该知识的那层——**本轮不做**（§16）。
2. **`delta` 只是打字机。** 正文以最终 message 为准；断线靠 `seq` 重放 +
   一次性快照 `GET /api/v1/agent/state`。
3. **契约里不出现 pi 术语。** 没有 `sessionManager`、没有 `RpcSessionState`、
   没有 `firstKeptEntryId`。relay 因此承担一次**改名**（§4.1）。
4. **模型永不书写 URL/路径。** 边界要说准：禁的是**契约自带字段**成为 locator
   （字段名与 id 值都在测试里钉死）；`payload` 内部由 capability 输出模型负责，
   它们发布 id 与显示名（`doc_id`、`file_name`），不发布可取回地址。
   前端沿用现有 `[[ev:…]]` 与 `GET /api/v1/library/evidence/{id}`
   （`frontend/src/hooks/useEvidenceDeepLink.ts` 已实现 `/e/`）。
5. **`error` 只表示 turn 级失败**（provider 流错误、引擎故障）。工具失败不进这里，
   走 `tool_result.ok=false` + `call_id`——那一行本来就在屏幕上。

### 4.1 relay 映射表（可行性证明，换引擎时照抄）

契约每个 kind 都对应 pi RPC 的一个真实事件，已逐个核对（`docs/json.md`、
`docs/message-types.md`、`dist/core/agent-session.d.ts`）：

| 契约 kind | pi RPC 来源 | relay 要做的事 |
| --- | --- | --- |
| `delta` | `message_update.assistantMessageEvent` = `text_delta` / `thinking_delta` | `channel` 取自**事件类型**（`contentIndex` 只选内容块，不区分通道） |
| `message_end` | `message_end.message`（pi 自称 authoritative） | 角色改名 `toolResult`→`tool`；`custom` 保留 |
| `tool_call` | `tool_execution_start(toolCallId, toolName, args)` | `toolCallId`→`call_id` |
| `tool_result` | `tool_execution_end(toolCallId, result, isError, durationMs)` | `payload` = `result.details`；`isError`→`ok`；**不用** `result.content[0].text`（那是 `JSON.stringify` 给模型看的） |
| `evidence_ref` | `payload.evidenceIndex`（`[[ev:e7]]` 手柄→完整 id 的表，随结果一起到）+ 正文手柄 | 手柄解析**不依赖** `ui/citations.ts`（那是 W3 要删的 TUI 件） |
| `goal` | `entry_appended(entry)`，`customType=="mbforge-goal"`（`tools/goal.ts:513,540,580,594,627`） | **只转发 lifecycle**：`begin/update/progress/complete/cancel`；`action:"tool"` 的调用轨迹喂 trajectory 与 eval fixture，不进 transcript |
| `queue_pending` | `queue_update(steering, followUp)`，两侧都是完整 `string[]` | `followUp`→`follow_up` |
| `compaction` | `compaction_start(reason)` / `compaction_end(reason, result)` | 取 `tokensBefore`/`estimatedTokensAfter`；**丢弃 `firstKeptEntryId`** |
| `interrupt` / `interrupt_resolved` | `extension_ui_request` / `extension_ui_response`（**入站**，引擎从不回显） | 引擎字段叫 `timeout`，映射成 `timeout_ms`；`editor` **没有** timeout，所以它永远不会自己过期；未回答的问题同时进 `/state`（§6、§15.1） |
| `settled` | `agent_settled(aborted)` | **`turn_id` 由宿主铸造**——引擎侧没有这个概念 |
| `error` | 无单一来源（流错误在 `assistantMessageEvent.error`，重试另有事件） | 聚合成 turn 级 |

`turn_id` 刻意不叫 `run_id`：本产品里 `run_id` 已经是 pipeline run（queue、logs、
artifacts），两套 id 同名会让前端水合必踩。

**宿主必须自造的字段是四个，不是三个**：`seq`、`ts`、`turn_id`、`message_id` ——
pi 的线格式里没有任何东西命名一条消息（`message_update` 只带 `usage` 与
`assistantMessageEvent`，消息本身无 id），所以 `message_id` 也由 relay 铸造，
并在 `agent_settled` 时把仍开着的对话框一并结算成 `expired`（引擎会静默自动回答，不发事件）。

**relay 不用 pi 的 `RpcClient`**：它的 `send()` 是私有的且自盖 `id`，而
`extension_ui_response` 必须携带**请求的** id；`stop()` 走 SIGTERM 而不是关 stdin。
所以 relay 自己按 `docs/rpc.md` 的 LF-only 规则给 `pi --mode rpc` 装管道。
构建产物在 `agent/dist/relay/host.js`（放进 `agent/dist` 才能让现有
`node --test "dist/**/*.test.js"` 一并跑到 relay 的测试）。

## 5. 富交互与可点击证据

数据链路已经齐了，缺的只是接线：

1. capability 返回已同时携带两半引用——`structure_evidence_id` / `structure_page` /
   `structure_bbox` / `mass_check`，与每条 reading 的 `evidence_ids`。
2. relay 把这些 id 原样放进 `tool_result.payload` / `evidence_ref`。
3. 前端用 `GET /api/v1/library/evidence/{evidence_id}` 解析 doc/page/bbox，交给
   `PdfCanvas` + `MoleculeOverlay` / `OcrOverlay` 画高亮。
4. 目标：一条 activity 表的每个数值旁挂证据芯片，点击 → PDF 滚动定位 + bbox 高亮 +
   分子叠加层点亮。这是把工作台从「看结果」变成「查结果」的那一步。

同批值得做：命令面板（会话/文档/goal 跳转）、会话内搜索、`goal` 卡片常驻。
图片走 `<img>`（`inspect_visual` 的 `image_base64`），sixel 那套不迁移。

## 6. interrupt 的真实边界（不要过度承诺）

pi 的 RPC 对话框是**阻塞式**的（`docs/rpc-extension-ui.md`：dialog 方法
"block until the client sends back an `extension_ui_response`"）。网页侧要做得比它好，
但只能好在两个点：

| 可挂起 | 不可挂起 |
| --- | --- |
| **pre-tool gate**：模型请求写操作前的确认 | tool 执行**中途**（`submit_extraction`、`inspect_visual`、`analyze_series` 一旦 await 就无法让出） |
| **`ask` 类人机问题**（select/confirm/input/editor） | 模型流式中途要求它反问 |

实现方式：relay 收到 `extension_ui_request` 时**不阻塞转发**——把未回答的问题挂在
`GET /api/v1/agent/state` 里，事件发 `interrupt`，前端刷新/换设备后仍能看到待答问题。
但 pi 进程侧仍是阻塞的：**这是单人本地下可接受的取舍**（阻塞的只是你正在看的那个会话），
也是 §2 明确保留的代价。不要把它写成「进程不持有等待」。

## 7. 分阶段

| 阶段 | 内容 | 验收 | 回退 |
| --- | --- | --- | --- |
| **W0 契约 + 探针** | §4 schema 的类型定义与 golden 样例；§8 不变量写测试；**schema 探针**（见下） | schema 有类型；不变量测试可跑；探针结论记录在案 | 纯文档 + 探针脚本，零风险 |
| **W1 web 宿主** | `agent/relay/` + `server/agent_host/pi_process.py`；后端 `/api/v1/agent/{events,state,prompt,abort}`；`/api` 代理加 WS/SSE；前端 `/agent` 只读 transcript + 工具行 + goal/queue 卡。**CLI 照常可用** | 网页实时看到终端同一段对话（同序、同工具行）；关掉 relay 显示 offline 而非空白 | 删新路由，CLI 无改动 |
| **W2 完整对话面** | composer（prompt/steer/abort/排队态）、`interrupt` 对话框、证据芯片 + PDF 高亮、会话列表（`switch_session`/`fork`） | 网页发一句 → 流式 → 点证据落到 PDF 页并高亮；全程不碰终端 | 页面是新增路由 |
| **W3 删除 TUI** | 删 `agent/src/ui/`（4,663）、`runtime/{tpsMeter,toolTraffic,sidePanel*,footer,mascot,brand,linkGateway,backendControl,frontendControl}.ts`；`scripts/cli.mjs` 收敛为 `mbforge serve` | 无引用；`agent` 只保留 tools/runtime(非 UI)/relay；测试全绿 | 不可回退，放最后 |
| **W4 云端（仅触发时）** | 见 §9 | — | — |

W1–W2 约 **1–2 周**拿回日常可用，期间 CLI 仍是主力。

### W0 的 schema 探针（20 行，先证伪最大未知）

`ChatClient`/工具编译是 §9 的最大风险，但它可以提前证伪：
**capability 的 `input_model.model_json_schema()` 是否能被目标 provider 接受为 tool schema。**
`read.py:284`、`read_visual.py:181` 专门 patch 过 `type: "object"` 以适配 discriminator
union 的根——OpenAI 系工具对嵌套 `oneOf` + `discriminator` 的支持不一致。

做法：取 1 个 capability 的 schema，发一次 tool-calling 请求，看模型能否正确填参。
结论决定「manifest → 工具定义」能否一字不动（只在 W4 触发时才需要）。
**W0 不做这件事也不阻塞 W1**：pi 自己负责工具定义。

## 8. 不变量与需要修订的规则

必须写成测试的不变量：

1. **provider 出口单一**：只有 `agent/` 内的 provider 调用；Python 侧不得 import 任何
   provider SDK（沿用并强化 `TODO/INDEX.md` 的 LLM ownership）。
2. **库写入只经 capability**：前端不直连 capability 写接口，写动作只以 prompt/steer 进入 loop。
3. **事件契约与引擎无关**：§4 schema 不出现 pi 专有字段名。
4. **模型永不书写 URL / 路径**：只发 id。

需修订的现存文档：

- `AGENTS.md` 前端一节：「display surface、无 `useMutation`、无 POST 路由」需收窄为
  「**库写入**仍只经 capability；前端可 POST **会话动作**」。§4 的动作集合就是这条的边界。
- `AGENTS.md` agent 一节：`agent/src/` 的 `ui/` 描述在 W3 后失效。
- `docs/README.md`：新增本文件，移除 `plan-agent-web-chat.md`。

**不需要**修订 `TODO/INDEX.md` 的 LLM ownership（这是本方案相对上一版的关键差异）。

## 9. 若将来必须云端（触发式，不在本轮范围）

触发判据：**需要一个进程服务多个用户**。到那一刻 §2 的四条冲突全部成立、pi 的四项优势
全部蒸发，才需要自建 Python loop。届时的路径：

- §4 契约不变 → 前端零改动，只换第二个实现者。
- `service/agent/{loop,context_policy}.py` + `ChatClient` port（OpenAI-compatible 起步）。
- 会话状态入 SQL（`sessions`/`messages`/`events`）——今天 `db/sqlite/schema.py` 的 19 张表
  里没有任何 `user_id`，这一步是新表，不是改表。
- `skills/` 与 `evalFixtures` 必须一起移植，不能随 `ui/` 删除。`research` 子代理的
  `spawnPiText()`（`runtime/piChild.ts`）需改成 asyncio 任务 + 同一 capability 子集。
- **对拍判据要分两层**，不能写「等价」：确定性层（capability 输入 schema 编译结果、
  同一输入的输出、`[[ev:…]]` 引用集合）可严格对拍；行为层（final answer 质量、工具覆盖率、
  步数分位）只能 A/B 盲评。原因是 pi 的 context policy（elision/compaction/注入）在
  Python 侧是分件移植的，差一轮 elision 就分叉。

## 10. `agent/` 各目录命运

| 目录 | LOC（非测试） | 文件 | 命运 |
| --- | --- | --- | --- |
| `ui/` | 4,663 | 24 | **W3 删除**。禁止往浏览器搬（42 列面板、sixel、footer） |
| `tools/` | 7,785 | 26 | 保留。`tools/capabilities.ts` + `endpoint/` 由 pi 继续用 |
| `runtime/` | 5,278 | 38 | 保留非 UI 部分；`{tpsMeter,toolTraffic,sidePanel*,footer,mascot,brand,linkGateway,backendControl,frontendControl}` 随 W3 删除 |
| 新增 `relay/` | ~400（估） | — | W1 新建 |
| `skills/` | — | 3 | **保留**，是最难复现的过程知识 |

`agent/src` 合计 **18,057 行**（非测试 15,460 + 测试 5,350）。

## 11. 风险

1. **pi 2.0 改扩展 API = 绑架 harness。** 这是本方案真正的成本（不是性能）。
   缓解：W1 把 relay 与 pi 的边界收敛到协议层（JSONL 命令/事件），
   `piChild` 只依赖 `RpcClient` 公开接口；`capabilities.ts` 已是 manifest 驱动，
   `endpoint/provider.ts` 已是抽象层——这三处是将来换引擎的接缝。
2. **阻塞式对话框。** 单人可接受（§6），但并发多窗口会让一个窗口被另一个的问题挂住。
   W2 需明确「同一 relay 只服务一个前端连接」或提示抢占。
3. **relay 成为单点。** 崩溃 = 网页不可用。缓解：受管子进程 + 明确的 offline 状态 +
   一键重启，不做静默重启。
4. **写通道扩面。** 首次出现「浏览器可触发的动作」，须同步收紧（§8 第 2 条）。
5. **范围风险。** 不顺手重写 pipeline；只碰 relay / 会话事件 / 对话面三块。

## 12. 被否决的方案

| 方案 | 否决理由 |
| --- | --- |
| pi 扩展内起环回桥，TUI 进程当宿主（`plan-agent-web-chat.md` 原方案） | 网页沦为终端的镜像；需重新实现一遍 transcript 聚合；浏览器被绑在必须开着 CLI 的进程上 |
| 快速云端化 + 自建 Python loop（本文早前版本） | 为一个「单人本地」需求付云端的账：两套运行时、provider 长尾自维护、丢失进程隔离与 prompt-cache 调优、1–2 周变 4–6 周 |
| FastAPI 直接暴露裸 RPC（无 relay） | 把 pi 协议泄漏成产品协议，§4 契约失去引擎无关性 |
| 前端直连 capability 写接口 | 拆掉「一切写经过模型」的审计链 |
| Python + TS 两套栈并存（本地走 pi、云端走 Python） | 两年内裂成两个产品，bug 与 UI 行为不再可比。云端应整体迁移，而非并存 |
| 在 pi 里加自定义 provider/工具扩展到够用 | 扩展 API 能改上下文与工具，改不了阻塞语义与存储归属；但**这两项在单人本地下不需要改** |
| 继续在 TUI 里做布局（右栏/侧栏） | pi 的布局面只到 `setWidget(above/belowEditor)`；`createChatViewport` 是纯 `VStack`，无法为侧栏让出列宽。这条需求本身由网页方案消解 |

## 13. 明确不做

- 不做多用户实时协作、不做共享会话链接。
- 不做「网页版终端」（xterm.js），不迁移任何 TUI 渲染件。
- 不在前端做领域推理或证据判定；前端只解析 id 并展示。
- 不把「LLM 塞回 pipeline 阶段」：Patent 阶段维持确定性规则。
- 不在 W1–W3 期间改 `service/capabilities/` 的语义或既有表结构。
- 不迁移 `agent/src/ui/` 的任何代码到浏览器。

## 14. 事实更正（相对本文早前版本）

| 早前表述 | 实际 |
| --- | --- |
| `api_surface.py` 172 行 | **129 行** |
| `agent/src` 16.6k 行 | **18,057 行**（非测试 15,460 + 测试 5,350） |
| 「S1 两引擎对拍判定等价」 | 行为层无法判等价，只能分层（§9） |
| 「interrupt 后进程/协程不持有等待」 | 只在 pre-tool gate 与人机问题两点成立（§6） |
| 「S5 删除 `agent/`」 | `skills/` 与 `evalFixtures` 是真资产，须迁移而非删除（§9） |

## 15. W1 接口规格（三个实现者的共同契约）

本节是 W1/W2 的实现规格。任何一方偏离本节，另外两方就会静默错位，所以**接口形状以本节为准**，
事件与状态载荷以 §4 / `src/mbforge/contracts/agent.py` 为准（Python 侧唯一真相源）。

### 15.1 后端 ↔ relay（stdio JSONL，一行一条，UTF-8，LF）

后端 spawn relay 并持有它的 stdin/stdout。stdout 只走协议，诊断走 stderr。

| 方向 | 记录 |
| --- | --- |
| 后端 → relay | `{"type":"action","action":<SessionAction>}`、`{"type":"shutdown"}` |
| relay → 后端 | `{"type":"ready","session_id","title","model","thinking_level"}`、`{"type":"event","event":<AgentEvent 信封>}`、`{"type":"state","state":{引擎侧字段}}`、`{"type":"fatal","message":str}` |

- **`seq` / `ts` / `turn_id` 由 relay 铸造**（引擎侧没有它们，§4.1）。
- **`state` 是推送，不是拉取**：relay 在 `busy`、`steering`/`follow_up`、`goal`、
  `pending_interrupts` 任一变化时**主动**发一条 `state`，后端存下最近一条用于 `GET /state`。
  理由有二：`agent_start` 在 §4.1 里刻意**不映射成事件**（「正在忙」是状态，不是要画进行程的东西），
  所以契约里没有回合开始事件；以及页面中途刷新时，客户端必须能在订阅流之前先拿到**当下**的
  `busy` 与未答问题，否则 composer 会显示错误的可用态。
  后端不发 `state` 请求记录 —— 没有往返关联就不要假装能拉。
- relay 把事件**追加写**进 `{library_root}/agent/events.jsonl`（上限 2000 行，滚动截断），
  启动时从该文件恢复 `seq`。于是后端重启、浏览器换标签页都能 `after=<seq>` 续流，
  不需要新增 `GET /api/v1/agent/messages` 路由。
  **恢复是两侧各自的义务**：relay 恢复计数器，后端在 spawn 之前把同一文件读回 ring
  （`RelayProcess(event_log=…)` → `EventHub.restore()`）——只恢复 `seq` 而 ring 是空的，
  `last_seq` 会和实际能回放的内容自相矛盾，页面刷新即空白。
- relay 退出码 0 = 干净退出；`fatal` 之后必须紧跟退出。

### 15.2 后端（`src/mbforge/`）

| 文件 | 职责 |
| --- | --- |
| `server/agent_host/relay_process.py` | `RelayProcess`：spawn / 读循环 / `send(SessionAction)` / `snapshot()`；**每条事件先过 `AgentEvent.model_validate`**，不合法就记 `error` 日志并丢弃（不让脏数据进前端） |
| `server/agent_host/event_hub.py` | `EventHub`：内存环形（`deque(maxlen=2000)`）+ `asyncio.Queue` 订阅者扇出；`publish` / `after(seq)` / `subscribe()` |
| `api/http/agent.py` | `/api/v1/agent` 路由：`GET /state`、`GET /events`（`EventSourceResponse`，`Last-Event-ID` 头优先、其次 `?after=`）、`POST /{prompt,steer,follow_up,interrupt_response,abort}`，请求体一律用 `contracts.agent` 的 typed model |
| `server/app.py` | 挂载 router；lifespan 里按 `MBFORGE_AGENT_RELAY`（`off` 默认 / `on`）启停 relay。**默认不启动**，所以现有测试与 CLI 行为不变 |

`GET /state` 在 relay 未运行时返回 `{"engine":"offline"}` + 其余字段为 `None`/空，
状态码仍是 200（offline 是正常业务态，不是错误）。库侧计数（`review_pending`、
`queue_active`、`queue_backlog`）由后端自己的 store 填，不来自 relay。

### 15.3 relay（`agent/relay/`）

| 文件 | 职责 |
| --- | --- |
| `src/contract.ts` | §4 的 TS 类型镜像（13 个 kind、`AgentState`、`SessionAction`） |
| `src/bridge.ts` | **纯函数**：pi RPC 事件 → 契约事件数组（§4.1 那张表）。不起进程，可单测 |
| `src/host.ts` | `RpcClient` 装配、`seq`/`ts`/`turn_id` 铸造、未回答 interrupt 的登记表与到期、events.jsonl 持久化、stdin 动作 → RPC 命令 |

必须按 §4.1 底部那张「映射到什么」的表实现，包括三条容易漏的：`confirm` 的答案是**布尔**、
`editor` 带 `prefill`、`timeout_ms` 到期由 relay 发 `interrupt_resolved{expired:true}`
（引擎侧会静默自动回答，不发事件）。

### 15.4 前端（`frontend/src/`）

| 文件 | 职责 |
| --- | --- |
| `api/http/agent.ts` | 类型镜像 + `getAgentState()` + `postAgentAction()` + `subscribeAgentEvents(cursor, onEvent, onStatus)`（**用 `EventSource`**：同源不需要 Authorization 头，重连与 `Last-Event-ID` 是浏览器自带的） |
| `components/agent/useAgentStream.ts` | 把事件流约化成可渲染的 transcript（`message_end` 覆盖同 `message_id` 的 delta） |
| `components/agent/*.tsx` | `AgentPage` / `Transcript` / `MessageRow` / `ToolRow` / `GoalCard` / `Composer` / `InterruptDialog`，全部走 `components/ui` |
| `App.tsx` + `Sidebar.tsx` | 新增 `/agent` 懒加载路由与入口 |

W1 = 只读 transcript（文字 / 思考 / 工具行 / goal 卡 / offline 态）；
W2 = composer（prompt·steer·abort·排队态）+ `interrupt` 对话框 + 证据芯片点击落到 PDF 高亮。
证据水合只用现有 hook 与 `GET /api/v1/library/evidence/{id}`，**不在前端复制任何领域判定**。

两条已实现但原规格没写的规则，留在这里当契约：

1. **乐观用户行的归属**：`prompt` 发送后前端先画一条本地用户行，等引擎回声
   `message_end(role="user")` 再收养。收养按**发送顺序 FIFO** 配对——引擎按收到顺序回声用户
   消息，所以连续发两条也不会错配。id 从不由模型书写，也不进契约。
2. **`busy` 来自 `state` 推送而不是事件**：`agent_start` 不映射成事件（§15.1），
   所以 `ToolRow` 的「进行中」只能靠 `tool_call` 有、`tool_result` 无来推断；
   回合级的忙/闲以 `/state.busy` 为准。

## 16. W0 落地状态与本轮决定（2026-11-30）

### 16.0 真机验收（W1 + W2，走完整链路 HTTP → relay → pi）

后端 `MBFORGE_AGENT_RELAY=on` 起在 18792，relay 作为子进程拉 `pi --mode rpc`：

| 验的东西 | 结果 |
| --- | --- |
| `/state` | `engine:"ready"`、真实 `session_id`/`model`、`review_pending:422` 来自 SQL —— 引擎半边与库半边确实合成在一处 |
| 纯文本回答 | `message_end(role:"user")` 回声 → `delta` → `message_end(role:"assistant")` → `settled(turn_id:"turn-5-1")`，顺序与内容正确 |
| `role:"custom"` | 上下文注入消息真的以 custom 角色到达 —— **契约若不收这个角色，这条会被校验丢掉**（review 打中的第 4 项在真机上成立） |
| 能力调用 | 2 组 `tool_call`/`tool_result`，`payload` 实测是 `{success, capability, data:{matches:[{doc_id…}]}}`，`call_id` 对得上 |
| 人在环 | `interrupt(select)` → `POST /interrupt_response` → `interrupt_resolved` → 101 条 delta → assistant 正好回答所选选项 → `settled`；作答期间 `/state` 是 `busy:true` + `pending_interrupts` 有值（**这条全靠 §15.1 改成 state 推送**，否则读到的会是 `busy:false` + 空表） |

真机才抓到的六个 bug（都已修，且都有测试或复核记录）：

1. **`RelayProcess` 用 `stderr=PIPE` 却不读 stderr** —— relay 与 pi 的诊断填满 4–64 KiB
   管道缓冲后，下一次写就把自己阻塞死：网页看着正常、回合却是冻的。现在 `start()` 起第二条
   任务逐行读 stderr 并进日志，`stop()` 一并取消。
2. **产物路径不一致**：relay 编译进 `agent/dist/relay/host.js`（为的是让现有
   `node --test "dist/**/*.test.js"` 跑到它），后端原来写死 `agent/relay/dist/host.js`，
   于是子进程根本起不来。`default_relay_command()` 已对齐，并把「后端不发 `state` 拉取、
   relay 主动推」补成 relay 的 `STATE_PUSH_KINDS` + 动作后推送。

3. **重启后网页是空的**：relay 侧 `EventLog.open()` 本来就从 `events.jsonl` 续上 `seq`，
   但后端的 ring 是纯内存的 —— `snapshot()["last_seq"]` 报 0、`GET /events` 回放空列表，
   于是刷新页面啥也没有，161 条历史只躺在磁盘上。现在 `RelayProcess` 拿一个显式
   `event_log` 路径（`server/app.py` 用 `event_log_path(relay_env())` 算），`start()` 先
   `read_event_log()` → `EventHub.restore()` 再 spawn；坏行（崩溃留下的半行、已经不合契约的
   旧记录）自己跳过，不会把前面的历史一起抹掉。路径不写成从 `env` 默认推导，否则测试会去读
   真库。实测：重启后 `last_seq:161`，`?after=0` 回放 161 条，新回合 `turn_id:"turn-161-1"`
   —— 纪元就是恢复出来的 seq，所以重启前后的 id 不可能撞。
4. **引擎不记得网页显示的历史**：`pi --mode rpc` 每次 boot 都开新会话，重启后网页能回放
   transcript，模型却一个字都不认识。`piLaunchPlan` 现在带 `--continue`（仅在
   `.pi-agent/sessions` 里已有会话时；空目录时 `--continue` 会让首次启动直接失败），
   `options.resume` 可关。实测：重启后 `/state` 报回的就是持有那 161 条事件的
   `01a22ce3-…`，再问一句它准确复述了本会话早先的 `resolve_document` 与两选项 select。

5. **启动 5 秒判定把健康的 boot 判死**：`runRelay` 用 `STATE_TIMEOUT_MS = 5000` 等第一次
   `get_state`，而 pi 要装完 extension/skills/session 才回答 —— 实测 4.5–4.7 s（fresh 4657ms、
   `--continue` 4500ms），机器一忙就越线，后端只看到 `pi never answered get_state`。
   现在首联用 `BOOT_STATE_TIMEOUT_MS = 60_000`，页面侧的 `state` 拉取仍留 5 s 预算（拿不到就用
   上一次好快照）；并且只有 `pi.isRunning` 为真才写 fatal，避免子进程已死时再补一条假死因。
   单跑 `node agent/dist/relay/host.js` 复现：`READY after 4468 ms`，`session_id` 正是
   恢复出来的 `01a22ce3-…`，`shutdown` 退出码 0。

6. **`dev:all` 下 relay 根本起不来**：`RelayProcess` 用 `asyncio.create_subprocess_exec`，
   而子进程支持是**事件循环**的特性 —— uvicorn 的 `asyncio_loop_factory(use_subprocess)`
   在 win32 且它自己要监督子进程（即 `--reload` / `--workers`）时返回
   `asyncio.SelectorEventLoop`，那个循环的 `_make_subprocess_transport` 直接
   `raise NotImplementedError`。所以项目自己的组合启动命令（`frontend/scripts/dev-all.mjs`
   带 `--reload`）必然让 agent 页 offline。现在换 `ThreadedRelay`：`subprocess.Popen` +
   每根管一个线程（stdout/stderr 读进 `queue.Queue`，stdin 由写线程 flush），
   循环类型不再参与；写走队列，卡死的子进程也无法把 POST 挂住。`spawn` 接缝保留，
   测试仍然注入 stub。回归 `test_the_relay_child_spawns_on_a_selector_loop_without_asyncio_subprocess_support`
   **起真进程**（`sys.executable -c`）在 `SelectorEventLoop` 上跑完 start→join→stop，
   stub 证明不了这件事。同一轮把 `dev-all.mjs` 的 `MBFORGE_AGENT_RELAY` 默认成 `on`
   —— 一条命令 = 后端 + relay + pi + Vite，`/agent` 是工作台侧边栏里的子路由，不是独立应用。

另外确认 `MBFORGE_LIBRARY_ROOT` 由后端从 `load_global_config()` 注入（relay 自己的兜底是
`<repo>/library`，改过配置就会写错地方）；`--offline` 只关模型目录刷新，不影响 provider 调用。
今天没有 `mbforge serve` 子命令（`__main__.py` 只有 `doctor` + legacy 位置参数），把 `serve`
立成正式命令是 W3 的活。

### 16.0b 视觉验收（真浏览器，截图看过）

`chrome --headless --screenshot` **拍不到这个页面**：`EventSource` 长连接让
`--virtual-time-budget` 永远不收敛，两次尝试都没落文件。可行做法是自己走 CDP
（Node 26 有全局 `WebSocket`）：导航 → 等 → `Page.captureScreenshot`。

页面确实渲染了完整对话（角色徽章 我/助手/工具、`ask` 工具行的「完成」徽标、
`思考过程` 折叠块、右栏本轮计数与 `上一轮 turn-5-4`、底部 composer）。**当时看到三个缺陷，现已全部修掉并量到归零**：

1. **实时追加不滚到底**。根因不是没写吸底 —— `Transcript` 一开始就有 stuck-to-bottom，
   而是**程序化滚动自己触发了 `onScroll`**，把用户误判成「已离开底部」，此后所有吸底被
   `stuckRef` 拒掉。修法：滚动前记一个 150ms 忽略窗口；再加 `ResizeObserver` 盯内容高度
   （markdown / mermaid / 图片落地会让高度在没有新事件的情况下继续变）。
   量到 `top = scroll - client`（1109 = 1895-786）才算修好。
2. **`role:"custom"` 的引擎注入上下文被当正文整段渲染**，一屏几乎全是它。
   现在 `custom` / `summary` 走 `CollapsibleSection` 默认折叠（新 i18n 键 `agent.injected`）。
   契约收这个角色仍然必须 —— 否则校验直接丢事件。
3. **横向溢出 519px**。根因是 64 位 hex 的 `doc_id` 没有断词点，而 `overflow-wrap` 在
   `white-space: pre` 下无效；`flex` 子项默认 `min-width:auto` 又拒绝收缩。
   修：行 `min-width:0` + `code` 用 `pre-wrap` + `overflow-wrap:anywhere`（正文只加
   `overflow-wrap`，避免改变 markdown 的空白折叠）。量到 `wide: []`、`hOverflow: 0`。

工具行仍直接吐原始 JSON（`{"kind":"select","title":…}`），这是唯一遗留的展示缺陷：
它需要的是「按 payload 形状给一行可读摘要」，属于前端展示件，不是契约问题。

### 16.0c 待办

- 工具行的可读摘要（上面那条遗留）。
- W3 删 TUI：**未做**，不可回退，等明确点头。

已落地：

| 文件 | 内容 |
| --- | --- |
| `src/mbforge/contracts/agent.py` | §4 契约类型（13 个 kind、6 个 part、5 个动作、`AgentState`/`PendingInterrupt`、`EVENT_KINDS` 派生、`to_sse`） |
| `tests/unit/architecture/test_agent_event_contract.py` | 9 测试：golden 往返、每 kind 必填字段、discriminator 严格性、四种对话框与布尔答案、无 locator、`payload` 不扫描的边界、动作/part 闭合 union、`seq`↔`Last-Event-ID`、`AgentState` 快照 |
| `tests/unit/architecture/test_llm_ownership.py` | 3 测试：全域禁 provider SDK、本地推理正对照、`agent_host` 专项 |
| `tests/unit/architecture/test_agent_write_surface.py` | 2 测试：写路径 allow-list、W1 前 `/api/v1/agent/` 必须为空 |
| `src/mbforge/server/agent_host/__init__.py` | 占位包，声明它是 **pi 子进程宿主**、不是 provider 出口 |

本轮定下的四件事（原来只是缺口，现在写进 §4）：

1. **`goal` 进契约**，来源是 `entry_appended` 的 `mbforge-goal` entry，只转发 lifecycle verb。
2. **`queue_pending` 进契约**，来源是 `queue_update`；不加就得为「排队态」写轮询。
3. **`compaction` 进契约**，否则长会话压缩在 UI 上表现为卡死。
4. **`settled.turn_id`**，避开与 pipeline `run_id` 同名。

延后（各有触发条件，不是遗漏）：

- **`refs` 抽取层**：本轮选「前端读原始 `payload`」。代价是能力输出结构成了前端契约的一部分。
  触发条件：出现第 2 个消费端（例如 CLI 报表或导出）需要同一份 id 时，
  再改为 capability 在输出模型上声明——那是加法，不是语义改动。
- **原始 `payload` 的体积**：不抽取的直接后果是 `inspect_visual` 的 `image_base64`（一页 PNG
  编码后数百 KB）会整块进事件流。**已定案**：relay 对 `payload` 设 **256 KiB** 上限，
  超限降级为 `payload: null` + `truncated: true` 并追一条 `notice` 说明被摘掉，
  图片本身仍走 `message_end` 的 `image` part。`payload` 不写进任何长期事件表
  （relay 自己的 `events.jsonl` 滚动 2000 行是唯一副本）。
- **`prompt.attachments` 的落地方式**：pi 的 RPC `prompt` 需要 base64 才能带图，
  relay 造不出来，所以附件是**写进消息正文**的名字，locator 形状的附件直接丢弃。
  这条是 §4 里 `attachments` 语义的实际边界，将来要真上传得换 RPC 的 images 参数。
- **W0 的 schema 探针**：需要真实 provider 凭据，且只有 §9 触发时才有意义（pi 自己负责工具定义）。
  不阻塞 W1，故未跑。
- **`MessageRole` 无 `system`**：有效系统提示走 `/state`，不进 transcript。若将来要展示
  「本轮工具集变化」，那是新 kind，不是往 role 里塞。
- **`ResourceRefs` 已删除**，但 `_reject_locators` 仍作用于 `evidence_id` 与 `attachments`。
  若 W1 接上真实 `run_id` 且其格式含 `/`，需要确认是格式问题还是该校验过宽。

一处待修的文档不一致（不属于本计划，但会误导 W1 实现者）：`AGENTS.md` 写
「The mounted HTTP surface is reads plus `/api/v1/capabilities`」，实际有 **13 个带 body 的读
POST**（`/api/v1/molecule/list`、`/api/v1/library/documents`、`/api/v1/pipeline/queue` 等，
已在 `test_agent_write_surface.py` 里逐项冻结为只读）。该句应改为「reads（部分经 POST body）+
capability invoke 是唯一写门」。
