# Documentation index

Use these living references when code and older notes disagree:

- [Preprint draft: evidence-first structure–activity extraction](preprint.md)
- [Structure–activity export contract and audit (2026-10-30)](qa/structure-activity-export-20261030.md)
- [Evidence-scoped Patent harness and real-provider audit (2026-10-30)](qa/patent-harness-20261030.md)
- [OCR/OXR bottleneck experiments and activity-reference design (2026-10-29)](qa/patent-ocr-bottleneck-20261029.md)

- [Architecture](wiki/architecture.md)
- [Data-flow topology](wiki/data-flow.md) — current write/read paths, stores, and
  redundancy audit
- [Pipeline contract](wiki/pipeline.md)
- [Activity ↔ molecule association](wiki/activity-association.md)
- [Patent analysis adoption rules](wiki/patent-adoption-rules.md)
- [Patent extraction forms (real-corpus catalog)](wiki/patent-extraction-forms.md)
- [Patent taxonomy and extraction matrix](wiki/patent-taxonomy.md)
- [Patent layout rules (13-document survey)](wiki/patent-layout-rules.md)
- [Relation-pair contract (ADR 0001)](adr/0001-relation-pair-contract.md)
- [Gold standard for relation pairs](plan-gold-standard.md)
- [HTTP API](api/README.md)
- [Development workflow](wiki/workflow.md)
- [Web-first agent (design, unimplemented)](plan-web-first-agent.md) —
  browser as the only chat surface, pi kept as the engine behind a relay;
  a Python loop is a cloud-triggered alternative, not this plan
- [Simplified jobs and global inference](plan-simplified-jobs-inference.md) —
  one job per document generation, one worker thread per job, and an in-process
  cross-document MolDet/MolParser scheduler; Phases 1–3 landed, Phase 4 open
- [Agent web chat page (superseded)](plan-agent-web-chat.md) — earlier
  loopback-bridge draft; its bridge protocol and `card` projection are void,
  superseded by the plan above
- [Active work](../TODO/INDEX.md)

## Archived plans

Executed and superseded plans are kept for history:

- [Source layout reorganization](plan-source-layout-reorganization.md) — implemented
- [Unify task_id into run_id](plan-unify-task-into-run.md) — executed
- [SLANet-1M as table parser](plan-slanet-1m-table-parser.md) — historical; replaced by the OpenCV table reader
- [Research workbench frontend acceptance](qa/research-workbench-20261013.md) —
  historical record of the removed research workspace (deleted 2026-11-10)
- [Patent analysis harness plan](plan-patent-agent-harness.md) and
  [literature/patent skills plan](plan-research-skills.md) — historical; the
  LLM-led Patent analysis and the web research skills were removed 2026-11-10
