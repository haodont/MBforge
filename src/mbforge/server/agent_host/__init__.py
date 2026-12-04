"""The backend's agent host: event ring, durable log, and the in-process session.

``python_agent.PythonAgentSession`` is the production implementation of
``/api/v1/agent/*``: PydanticAI runs the turn loop, and this package mints the
``contracts.agent`` envelope and persists ``{library_root}/agent/events.jsonl``.
There is no relay child and no Node runtime.

The provider boundary is PydanticAI: ``foundation/llm/model.py`` constructs the
one OpenAI-compatible model. ``tests/unit/architecture/test_llm_ownership.py``
keeps a direct vendor SDK import out of ``src/mbforge``.
"""
