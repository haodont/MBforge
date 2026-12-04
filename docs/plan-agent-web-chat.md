# 前端 Agent 对话页（`/agent`）设计

> **Status (2026-11-30): 设计待评审，未实现。** 本文只描述方案，不含已落地代码。
> 目标读者：改 `agent/` 或 `frontend/` 的实现者。

## 1. 结论先行

在前端加一个 `/agent` 页面，读**同一个 pi 会话**的实时 transcript，并能发送 prompt。
消息不经 Python：`agent/` 进程内起一个环回 HTTP 桥，前端直连，pi 仍然是唯一碰 provider 的
东西，所有库写入仍然由 agent 调 `service/capabilities/` 完成。

被否决的两条路，理由见 §8：后端代理 `pi --mode rpc`（违背 LLM ownership）、
独立 RPC 侧车进程（与 TUI 会话不是同一个 context）。

## 2. 现状与硬约束

| 事实 | 位置 | 对设计的影响 |
| --- | --- | --- |
| 后端没有写通道；`api/http` 全是 GET，唯一的 POST 是诊断上报 | `frontend/src/api/http/`、`get_api_surface` | 不能靠“新增一个后端写路由”实现聊天 |
| 后端不碰 provider，`server/llm/` 已删除 | `TODO/INDEX.md` §LLM ownership | Python 不能做 agent 传输代理 |
| 前端是 display surface，不是操作面 | `AGENTS.md` frontend 一节 | `/agent` 里任何写操作都必须落到 capability 调用 |
| pi 的会话归属 CLI 进程，持久化在 `agent/.pi-agent/sessions/*.jsonl` | 实测目录 | 桥必须活在 CLI 进程里，浏览器只是它的一个视图 |
| 已有环回 + HMAC + Origin 白名单的先例 | `agent/src/runtime/linkGateway.ts` | 桥照抄这套信任模型，不发明新的鉴权 |
| Vite 只把 `/api` 反代到后端 | `frontend/vite.config.ts` | 桥是新端口，跨源，需要显式 CORS + 校验 |
| TUI 扩展对话框（`ask`/`confirm`）只在交互模式存在 | `docs/extensions.md` RPC 一节 | 桥必须能表达“这个决定请回终端做” |

`pi` 侧可用的钩子已经全部在 `agent/src/extension.ts` 里注册（`agent_start`、
`message_start/update/end`、`tool_execution_start/end`、`agent_settled`、
`session_start/tree/shutdown`），入站方向有 `pi.sendUserMessage()`。**不需要新的 pi 能力。**

## 3. 架构

```
浏览器 /agent
   │  fetch(stream)  Authorization: Bearer <bridge-token>
   ▼
agent/src/runtime/agentBridge.ts      (127.0.0.1:0, 仅环回)
   │  ├─ POST /prompt   → pi.sendUserMessage()
   │  ├─ GET  /events   → SSE-ish 流，回放 seq 之后的投影事件
   │  ├─ GET  /state    → 重连快照（run 状态、目标、队列、review 计数）
   │  └─ POST /abort    → 中断当前 run
   ▼
agent/src/runtime/eventBus.ts         (pi.on 回调 fan-out → 投影 → 广播)
   ▲
   │  pi.on(...) 现有订阅保持不变
pi agent session  ──►  TUI 仍照常渲染，两者看同一份 context
```

### 3.1 三条必须守住的性质

1. **单写者**：桥绑定当前活着的 pi 进程。浏览器发的 prompt 会同时出现在终端
   transcript 里，因为没有第二个会话。这是特性（终端和网页是同一段对话），
   必须在 UI 上写明，否则用户会以为是两个 agent。
2. **桥随 CLI 死**：CLI 退出、桥端口消失。前端必须把这种情况渲染成明确的
   “agent offline + 启动命令”，而不是空 transcript 或无限重连动画。
3. **降噪投影**：TUI 事件里混着终端专用内容（工作指示器帧、42 列面板、
   footer 的 token/TPS）。广播给浏览器前只保留
   `text / thinking / tool / goal / queue / review / error`，其余丢弃。

## 4. 线上协议

token 由 CLI 在启动桥时生成（32 字节随机），经 URL fragment 传给页面，
页面用 `Authorization` 头回传：**fragment 不进服务端日志，header 不被
`EventSource` 限制**——因此事件流用 `fetch` + `ReadableStream`，不用
`EventSource`。

```jsonc
// POST /prompt
{ "id": "c-1", "text": "统计 31fc28463eaa 这篇的 IC50 分布" }
// → 200 { "id": "c-1", "accepted": true, "queued": false }

// GET /events?after=128   (SSE 帧格式, content-type: text/event-stream)
{ "seq": 129, "kind": "assistant_delta", "text": "我先读一下" }
{ "seq": 130, "kind": "tool_start", "call_id": "t-7",
  "tool": "query_activities", "summary": "doc 31fc28463eaa · IC50" }
{ "seq": 131, "kind": "tool_end", "call_id": "t-7", "ok": true,
  "card": { "type": "table", "columns": [...], "rows": [...] } }
{ "seq": 140, "kind": "settled", "aborted": false }

// GET /state
{ "session": "01a22b07-…", "model": "deepseek/deepseek-v4.1-flash",
  "busy": true, "last_seq": 140,
  "goal": { "id": "goal-1", "title": "...", "status": "active" },
  "queue": { "active": 1, "backlog": 2, "gate_ready": true },
  "review": { "pending": 12 } }
```

`card` 是**投影层唯一懂业务的部分**：它把 capability 结果压成前端已能渲染的
形状（`table` / `evidence` / `molecule` / `error`），复用现有
`components/ui/DataTable`、`MoleculeLibrary` 的展示组件与
`chat/markdownExtensions.tsx`（SMILES、Mermaid、LaTeX 已实现）。
模型写在正文里的 `[[ev:…]]` 在前端**直接复用**现有
`/e/<evidence_id>` 深链，不新增解析规则。

## 5. 鉴权与安全

- 监听 `127.0.0.1:0`，端口随机；`server.unref()`（照 `linkGateway`），
  不让桥成为进程退出的原因。
- 每个请求校验：`Authorization` 常量时间比较 + `Origin` 必须等于
  `frontendAddress().baseUrl`（`runtime/frontendControl.ts`，与
  `ui/citations.ts` 渲染链接用同一个函数，保证页面地址与白名单一致）。
- 桥只接受本会话的 token；会话重建（`session_start`）换 token、断开所有流。
- **不做**：把 token 写进 `{library_root}/.mbforge/capability-token`
  （那是 capability 写权限的钥匙，两者不可混用）。
- 桥不暴露任何文件系统路径；`card` 里只出现 doc_id / evidence_id 这类
  库内标识。

## 6. 失败模式

| 场景 | 现象 | 处理 |
| --- | --- | --- |
| CLI 未运行 | 端口不存在 | 页面渲染 “agent offline”，给出 `npm --prefix agent run cli`；不自动轮询重试打日志 |
| 桥重启（会话切换） | 旧 token 失效 | `/state` 返回 401，页面清空并提示重连，不保留半截 transcript |
| 浏览器断流 | 事件流中断 | 用 `last_seq` 重连 `GET /events?after=n`，服务端保留最近 N=2000 帧环形缓冲 |
| 桥收到 prompt 时 run 未结束 | pi 排队 | 响应带 `queued: true`，UI 显示“已排队”，不假装已开始 |
| agent 需要人决策（`ask`/对话框） | 终端独占 | 投影为 `kind:"needs_terminal"`，页面显示“请回终端回答”，不在网页伪造输入 |
| 后端 offline（与 agent 无关） | capability 调用 403/500 | 沿用现有 health 语义，与桥状态分开显示，避免把两件事混成“全挂了” |

## 7. 分阶段与验收

### P0 只读镜像（只改 `agent/`）

- `runtime/eventBus.ts`：把现有 `pi.on(...)` 回调改成 fan-out + 投影；TUI 行为不变。
- `runtime/agentBridge.ts`：`GET /state`、`GET /events`，**不含 POST /prompt**。
- `frontend/src/components/agent/`：只读 transcript（文字 + 工具行 + 目标卡）。
- 验收：终端跑一轮真实 run，网页同步出现同样顺序的文字与工具行；
  关掉 CLI 后网页显示 offline 而非空白；`npm --prefix agent run lint && npm --prefix agent test` 绿。
- 测试只需要一条：`eventBus` 的投影对一段**固定事件序列**（含一个被丢弃的
  终端专用事件）产出确定输出。桥的 socket 层照 `linkGateway.test.ts` 的做法
  只测纯函数部分（投影 + seq 回放），不起真实端口。

### P1 可对话（`agent/` + `frontend/`）

- `POST /prompt`、`POST /abort`，事件流加 `assistant_delta`。
- 前端 composer：发送 / 中断 / 排队标识；流式文字与工具行合流。
- 验收：网页发一句、终端能看到同一句、两边 transcript 顺序一致；
  中断有效；并发发送不为第二个 run 创建第二条会话。

### P2 完整工作台

- 会话列表（读 `agent/.pi-agent/sessions/*.jsonl`，只读，切换要显式确认，
  因为切换会替换 context）。
- `card` 覆盖 `evidence` / `review` / `activity table`，正文 `[[ev:…]]` 点击在页内展开。
- 验收：从网页点一条 evidence 卡片能落到 PDF 页并高亮（复用现有 `/e/<id>` 路由）。

## 8. 被否决的方案

| 方案 | 否决理由 |
| --- | --- |
| 后端新增 `/api/v1/agent/chat` 并代理 `pi --mode rpc` 子进程 | 把 agent 传输塞回 Python，与 `TODO/INDEX.md` 的 LLM ownership 直接冲突；且后端将持有 provider 会话状态 |
| 独立 RPC 侧车进程 | 不是 TUI 那个会话：context、goal、evidence 索引、记忆全部是第二份，等于两个 agent |
| `pi --mode json` 一次性调用 | 每次一个新 run，无会话延续，无法承载对话 |
| 继续在 TUI 里做侧边面板 | 与本次目标无关，且 pi 的布局面只到 `setWidget(above/belowEditor)`（前一轮结论） |

## 9. 风险与回退

- **最大风险是“两个视图漂移”**：桥只做单向投影，任何状态都以 pi 事件为准，
  前端不维护自己的 transcript 副本，断流靠 `seq` 重放。回退方式：删掉
  `agentBridge.ts` 与 `/agent` 路由，`eventBus` 退化为直通订阅，TUI 无改动。
- **次风险是 token 泄露到浏览器历史**：用 fragment + 单次会话 token，
  会话结束即失效。
- **不做**（明确非目标）：网页里做 review 决策、在网页触发写 capability、
  把 TUI 的 42 列面板逻辑搬到浏览器、多用户共享同一桥。
