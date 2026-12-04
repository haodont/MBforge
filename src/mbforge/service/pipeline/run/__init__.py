"""Runner subpackage — decomposed orchestration for ``pipeline.runner.run_pipeline``.

Split the monolithic ``run_pipeline`` into focused collaborators:

- ``events``: ``PipelineEventSink`` (observability / job_log recording).
- ``context``: the runner DTOs, ``PipelineContext`` and ``RunContext`` (shared and per-invocation state).
- ``sequential``: ``StageRunner`` (executes the one stage the queue claimed).
- ``finalize``: ``Finalizer`` (run completion and failure/cancel cleanup).

Public symbols stay importable from ``mbforge.service.pipeline.runner``.
"""
