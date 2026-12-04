---
name: patent-retrieval
description: Find the patents of a target on EPO OPS and bring them into the library without parsing the same invention twice. Build the query from the corpus' own classification codes, page the OPS search, collapse DOCDB families, hand the number list to download/import, then verify family links from the printed priority numbers on page 1. Use for "find more patents on <target>", "expand the sample corpus", "which of these files are the same invention", "add the US/JP/WO counterpart", and before bulk-importing patents from an external source.
---

# Patent retrieval

One loop: decide the query → ask OPS → collapse to families → import one document
per family → verify the families from the pages themselves → report what was
skipped and why. This is an acquisition skill; parsing and binding are other
skills' work (`patent-activity-binding` starts once the document is `ready`).

## 红线（不可越界）

- **`import_pdf` 是唯一入库方式**：它注册文档并自动排队 Extract → Markdown。
  不要用脚本直接写库、不要把 PDF 复制进 `storage/` 冒充已入库。
- **凭证只走环境变量或 `--credentials` 文件**：key/secret 不写进仓库、不写进
  `SKILL.md`、不贴进对话、不进记忆。
- **没有 key 就不要伪造结果**：`--dry-run` 只打印查询式；无 key 时退回"号码清单"
  路径（见第 3 步），绝不编造检索命中。
- **同族 ≠ 同内容**：族号只用于"这是同一件发明的几次申请"，不用于整篇跳过（见下）。
- **导入期间不改 `src/`**：后端 source reload 会把在途 run 记成
  `Pipeline cancelled by user`。要改代码先等队列空。
- 检索语言里不要出现"我猜该靶点有 N 篇"：数量只能来自 OPS 的
  `@total-result-count` 或本地实测。

## 前置：凭证与配额

门槛只有一处——EPO OPS 的免费 key（`https://developers.epo.org` → Register →
My Apps → Create new app → 服务选 Open Patent Services → 抄下 Consumer Key /
Secret）。免费额度按数据量计（约 4 GB/月）并带每分钟限流，商业用途需另签协议。

```bash
export EPO_OPS_KEY=...   EPO_OPS_SECRET=...
# 或者：--credentials ~/ops.json，内容 {"key": "...", "secret": "..."}
```

## 第 0 步：先用已有语料定查询式，不要从零猜

分类号、申请人、活性词汇都从**已入库文档的首页**统计得来，比凭经验猜准；换个靶点
重跑一条命令即可（读的是你手上那批 PDF 的首页 OCR）：

```bash
python docs/skills/patent-retrieval/corpus_terms.py <已入库 PDF 目录> --top 10
```

MRGPRX2 语料（54 篇首页实测，2026-11-16）的前排：

| 分类号 | 文档数 | 分类号 | 文档数 |
|---|---|---|---|
| `C07D471/04` | 19 | `A61K31/519` | 17 |
| `C07D401/12` | 16 | `A61P17/00` | 17 |
| `C07D487/04` | 16 | `A61P29/00` | 14 |
| `C07D401/14` | 11 | `A61K31/4709` | 10 |

文本词：`MRGPRX2`、`MrgX2`、`MAS-related G protein-coupled receptor X2`。

申请人（首页印刷，用于 `--applicant` 收窄，已按出现次数排序）：武汉人福创新药物
研发中心、Incyte Corporation、GLAXOSMITHKLINE INTELLECTUAL PROPERTY
DEVELOPMENT、The University of Hong Kong、Dermira, Inc.、Solent Therapeutics、
KYORIN PHARMACEUTICAL、SEPTERNA, Inc.、北京普祺医药科技、The Regents of the
University（OCR 带连字符，用前对照首页）。

入库后要能对上的读法：这批专利的活性表以 `IC50`（nM）为主，靶点字段写
`MRGPRX2`，同表还常印 `Cmax`/`AUC`/`LC-MS` 列——检索回来先确认新文档是否真有
这几列，而不是假设它有。

## 第 1 步：打印查询式并人工过一眼

```bash
python scripts/patent_search.py --target MRGPRX2 --dry-run
python scripts/patent_search.py --target MRGPRX2 \
    --applicant GlaxoSmithKline --date-range "2020 2026" --dry-run
```

输出是 `(txt="MRGPRX2" or …) and (cpc=C07D471/04 or …)` 形状的 CQL 与完整 URL。
**先看再发**：`cpc=` 的写法、`pd within` 的日期区间是唯一无法离线验证的部分。

## 第 2 步：冒烟 → 全量

```bash
# 冒烟：1 页、不取 biblio，只花几次调用，验证 CQL 方言
python scripts/patent_search.py --target MRGPRX2 --pages 1 --no-biblio \
    --out .tmp/ops-smoke.csv

# 全量
python scripts/patent_search.py --target MRGPRX2 \
    --out .tmp/mrgprx2-candidates.csv --numbers-out .tmp/mrgprx2-numbers.txt
```

产物：`*.csv` 每个 **DOCDB 族**一行（`family_id, representative, title,
applicants, filing, members`），`*-numbers.txt` 是扁平公布号清单。响应缓存在
`.tmp/ops-cache`，重跑不重复花配额；403 要区分"鉴权失败"与"限流"，脚本会打印
`X-Throttling-Control`。

## 第 3 步：没有 key 时怎么办（2026-11-16 实测）

免密钥的**关键词检索**接口目前一个都不可用，不要在这上面继续试：

| 尝试 | 结果 | 结论 |
|---|---|---|
| `patents.google.com` | 连接失败 | 被墙，不能作为依赖 |
| `search.patentsview.org` / `patft.uspto.gov` / `ped.uspto.gov` | 不可达 | US 免密钥 API 路线关闭 |
| `patentscope.wipo.int/search/...result.jsf` | 302 → 1 KB 空壳 | 需要浏览器 JS 会话 |
| `worldwide.espacenet.com`、`www.patentguru.com` | 403 / 468 Cloudflare | 同上 |
| `www.lens.org` | 405 | 要账号 key |
| ChEMBL（`activity` → `document.patent_id`） | 可用，但 MRGPRX2（`CHEMBL5849`）499 条活性只映射到 **1 篇**专利 | 对专利发现几乎无用 |

可用的两条零凭证通道：

**A. 浏览器检索一次 → 号码清单 → 本地接管（推荐，现在就能用）**

在 Espacenet / PATENTSCOPE / CNIPA / 智慧芽 / incoPat 里用第 0 步的分类号+关键词检索，
导出或复制公布号到文本文件（每行一个，可带 `#` 注释），然后全部离线处理：

```bash
# 1) 号码归一化（无网络、无凭证；无法解析的行会逐条报出并以 exit 1 结束）
python scripts/patent_search.py --numbers .tmp/numbers.txt \
    --out .tmp/numbers.csv --numbers-out .tmp/numbers-docdb.txt

# 2) 逐号确认是否已在库（resolve_document，按公布号），已入库的跳过
# 3) 下载 PDF → import_pdf → family_keys.py 折族（第 4、5 步）
```

实测支持的输入形状：`WO2021092240A1`、`US-20240366606-A1`、`CN119504738A`、
`EP.4014358.A1`、`JP2025-90638A`、`KR 10-2024-0196154` 都能归一到
`CC.NUMBER.KIND`。

**B. EPO Publication Server（免密钥，但只能按号/按日取，不能检索）**

```
https://data.epo.org/publication-server/rest/v1.2/publication-dates            # 可用的公布日
https://data.epo.org/publication-server/rest/v1.2/publication-dates/20261111/patents
https://data.epo.org/publication-server/rest/v1.2/patents/EP4836673NWA1        # XML / HTML / ZIP
```

ZIP 里是 PDF，可用于 **EP** 文档的自动下载（US/CN/JP 不提供）。它解决不了“找哪篇”，
只解决“已知号码后怎么拿到文件”。

所以：没有 key 时，把检索这一步交给浏览器（人工一次），把可自动化的部分（号码归一化、
查重、折族、入库、入库后核对）全部留在本地——这正是本 skill 的分工，
OPS key 到位后再把第 1、2 步接上即可。

## 第 4 步：下载并入库

```python
import_pdf(path="inbox/US20240366606A1.pdf", title="US20240366606A1 (English, scan)")
```

`import_pdf` 返回 `doc_id/job_id` 并自动排 Extract → Markdown。规模感（实测）：
单篇 214 页的 Extract 约 828 s（≈3.9 s/页），5 篇 647 页约 40 分钟；期间只读不写源码。

## 第 5 步：用首页优先权号独立复核族关系

OPS 的族号是来源给的；下载后应当用页面自证一遍，两者不一致时以页面为准。

```bash
python docs/skills/patent-retrieval/family_keys.py <pdf 目录> --json .tmp/families.json
```

规则：归一化成纯数字（≥7 位）→ 两篇共享任一号码即连边（并查集，可传递）→
输出族与落单文档。实测 54 篇：13 族覆盖 30 篇，每族只解析一篇可省 **17 篇 /
2744 页（30%）**。

**同族检测已经是默认步骤，不需要单独跑这一节**（2026-11-28）：
`import_pdf` 注册文档时就调用 `service/use_cases/documents/family.py`，把键写进
`documents.family_keys`、兄弟篇写进 `documents.family_of`；Extract 结束时对扫描件再跑
一次（`allow_ocr=True`，因为导入路径不能加载 OCR 模型）。所以入库后直接看
`document_read(part="info")` 或工作台标签就能拿到族关系；`family_keys.py` 只在批量
预检**库外**文件（还没入库）时用。三点与本节脚本不同、必须知道的：

- **只认申请号/优先号，不认公布号**。ISR 附录（WO 最后几页）印的是*被引文献*的同族，
  `WO2025002360A1` 里出现 `IL 292693 A`；把它当键会把两件无关发明连成一族。
  生产模块因此固定接受 7 种申请/优先号形态，实测复现 13 族/30 篇且该篇仍落单。
- **末页会一起读**，但不是为了多找号码：实测末两页只在 9 篇上新增 10 个键，每一个
  要么首页已有、要么是另一件发明的申请号——读它正是为了证明附录不能铸键。
- **判定是数字，所以韩文也成立**：KR20250121245A 的谚文正文读不出，但
  `10-2025-0012099` 读得准，这是韩文专利唯一可靠的入库期去重信号。

## 第 6 步：跳过哪些页，谁来定

同族只共享"优先权日提交的那份说明书"。实测同一族的页数跨度极大：

| 族 | 成员页数 | 倍差 |
|---|---|---|
| IL292690A / JP2025148482A / US20260027089A1 / WO2021092240A1 | 185 / 176 / 100 / 189 | 1.9× |
| TW202237124A / WO2022111473A1 | 455 / 138 | 3.3× |
| US20240366606A1 / WO2023039448A1 | 73 / 156 | 2.1× |

- **可以复用**：说明书正文、实施例、化合物表、附图。
- **必须各自读**：权项页（continuation/CIP 可主张不同范围，CIP 还能加母案没有的内容）、
  本地新增的实施例/活性表、译文带来的编号差异。
- 因此默认策略是"**每族至少入库一篇，其余篇标注为族成员并只补差异页**"，并在报告里
  写清补了哪几页、为什么。整篇跳过只在用户明确同意时做，且要留下理由与页证据。

## 已知坑（都是实测踩过的）

1. **`\b` 在 CJK 与数字之间不存在**（两者都算 `\w`）：`美國63/680,833` 用
   `\b` 规则永远匹配不到，整个繁中首页看起来"无标识"。用 `(?<!\d)` / `(?!\d)`。
2. **CN/TW 的优先权印法不同**：`(66)本国优先权数据 202311089453.1`，只用 US/WO 的
   `62/123,456` 形状会漏掉所有中文申请。
3. **图像指纹对同族无效**：首页 pHash 在同族 16 对与异族 1415 对之间中位数都是 26 bit，
   阈值 ≤12 bit 只抓到 3/16 且误报 158 对。不要用图片相似度判重。
4. **OPS 403 有两种含义**：token 无效或配额/限流；看 `X-Throttling-Control`。
5. **一个族在本地可能只有部分成员**：`family_keys.py` 的"落单"不等于"没有同族"，
   只是这一批文件里没有共享号码的伙伴。`documents.family_of` 里可能保留着库外成员的
   标签（例如只有 `IL292693A` 入库时仍写 `IL327903A/WO2021092264A1`），这是刻意的：
   重算只能看到库内行，覆盖掉它等于丢掉已知的族信息。
6. **首页两栏会把地址读进申请人字段**：`(71)申请人` 后面紧跟注册地址，甚至相邻栏
   的字段（`Related U.S. Application Data`、CPC 代码）也会被同一行读出。
   `corpus_terms.py` 已清洗（公司后缀截止、地址起始词丢弃、中文按组织机构后缀截断），
   但 `--applicant` 用前仍要对照首页核一遍。

## 交付检查表

- [ ] 查询式（CQL）、检索日期、来源、命中数写进 `work_state`，否则语料不可复现。
- [ ] CSV 的族数与 `@total-result-count` 对得上；翻页到底（脚本按 Range 分页）。
- [ ] 入库后 `library_briefing` 的文档数增加量与预期一致；每篇 `document_read(part="info")`
      确认 `has_patent_facts`。
- [ ] 族关系有本地页面证据（`family_keys.py` 输出），并写进报告的"省下多少页"。
- [ ] 未入库的族成员逐个列出并给原因（用户决定跳过 / 只补差异页 / 等待下载源）。

## 未验证项（首次真实调用时确认）

OPS CQL 的 `cpc=` 写法、`Range` 分页在第二页之后的行为、biblio 的 JSON 层级
（`exchange-documents` → `exchange-document` → `bibliographic-data`）。任一处不符时
脚本会报错并打印 OPS 原始响应，不会写出半张表；按报错修正查询式或字段路径即可。
