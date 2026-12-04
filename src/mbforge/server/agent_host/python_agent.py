"""In-process agent session for the web workbench.

The browser talks only to ``/api/v1/agent/*``. This object is the backend's
implementation of that contract: it owns the turn loop, mints the event envelope
(``seq`` / ``ts`` / ``turn_id`` / ``message_id``), persists the event log, and
turns the engine's updates into typed ``contracts.agent`` events. It replaces
the Node relay and its provider child; there is no second runtime.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic_ai.models import Model

from mbforge.contracts import agent as contract
from mbforge.contracts.agent import SessionAction
from mbforge.foundation import config as app_config
from mbforge.foundation.capability_token import capability_token_path
from mbforge.foundation.errors import ConflictError
from mbforge.foundation.llm import resolve_provider_settings
from mbforge.foundation.llm.config import ProviderSettings
from mbforge.foundation.logger import get_logger
from mbforge.foundation.paths import SOURCE_ROOT
from mbforge.service.agent import (
    AgentEngine,
    Compaction,
    EvidenceFound,
    ImagePart,
    InterruptAsked,
    InterruptResolved,
    MessageCompleted,
    Notice,
    TextDelta,
    ToolCallCompleted,
    ToolCallStarted,
    TurnFailed,
    TurnSettled,
)
from mbforge.service.agent.goals import GoalStore
from mbforge.service.agent.goals import snapshot as goal_snapshot
from mbforge.service.agent.memory import MemoryStore
from mbforge.service.agent.prompt import build_system_prompt, compose_system_prompt
from mbforge.service.agent.research import ResearchRunner
from mbforge.service.agent.runtime import create_agent
from mbforge.service.agent.session import (
    CONVERSATION_FILENAME,
    LEGACY_SESSIONS_DIR,
    ConversationStore,
)
from mbforge.service.agent.skills import SkillLibrary
from mbforge.service.agent.stores import AgentStores
from mbforge.service.agent.subagent import SubagentProgress, SubagentRunner
from mbforge.service.agent.subagent_presets import (
    SUBAGENT_PRESET_PARTS,
    SubagentCatalog,
)
from mbforge.service.agent.tools import (
    CapabilityInfo,
    CapabilityInvoker,
    CapabilityManifest,
)
from mbforge.service.agent.tools.box import (
    build_toolset,
    register_research,
    register_state_tools,
    register_subagent,
)
from mbforge.service.agent.tools.capabilities import payload_within_limit
from mbforge.service.agent.work_state import WorkStateStore
from mbforge.service.capabilities import all_capabilities

from .contract_parts import contract_part
from .event_hub import EventHub
from .event_log import AgentEventLog
from .markdown_links import linkify_workbench_markdown

logger = get_logger(__name__)


def agent_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Process environment plus the configured library root for the event log."""
    values = dict(env if env is not None else os.environ)
    root = app_config.load_global_config().library_root
    if root:
        values["MBFORGE_LIBRARY_ROOT"] = str(root)
    return values


def backend_url_from_env(env: dict[str, str] | None = None) -> str:
    """The loopback URL capability calls use from inside the same process."""
    values = env if env is not None else dict(os.environ)
    explicit = values.get("MBFORGE_BACKEND_URL")
    if explicit:
        return explicit.rstrip("/")
    host = values.get("MBFORGE_BACKEND_HOST") or "127.0.0.1"
    port = values.get("MBFORGE_BACKEND_PORT") or "18792"
    return f"http://{host}:{port}"


def registry_manifest(library_root: Path) -> CapabilityManifest:
    """Compile the live registry without an HTTP round trip.

    Startup builds the tool list before uvicorn accepts connections, so fetching
    the manifest from our own port would deadlock. Invocation still goes through
    the capability HTTP route, which keeps the token gate and one write door.
    """
    return CapabilityManifest(
        capabilities=tuple(
            CapabilityInfo(
                name=capability.name,
                description=capability.description,
                mutating=capability.mutating,
                input_schema=capability.input_model.model_json_schema(),
            )
            for capability in all_capabilities()
        ),
        token_path=str(capability_token_path(library_root)),
    )


class PythonAgentSession:
    """One conversation, owned by the backend process."""

    def __init__(
        self,
        hub: EventHub,
        *,
        library_root: Path | str,
        backend_url: str,
        workspace: Path | str = SOURCE_ROOT,
        event_log: Path,
        settings: ProviderSettings | None = None,
        model: Model | None = None,
    ) -> None:
        self._hub = hub
        self._library_root = Path(library_root)
        self._backend_url = backend_url
        self._workspace = Path(workspace)
        self._log = AgentEventLog(event_log)
        self._state = "offline"
        self._busy = False
        self._reload_requested = False
        self._failure: str | None = None
        self._engine: AgentEngine | None = None
        self._toolset: Any = None
        self._stores: AgentStores | None = None
        self._model = model
        self._settings = settings
        self._invoker: CapabilityInvoker | None = None
        self._turn_task: asyncio.Task[None] | None = None
        self._turn_counter = 0
        self._current_turn_id: str | None = None
        self._message_counter = 0
        self._message_ids: dict[str, str] = {}
        self._interrupt_counter = 0
        self._pending: dict[str, asyncio.Future[str | bool | None]] = {}
        self._pending_rows: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._state == "ready" and self._engine is not None

    @property
    def engine(self) -> str:
        return self._state

    async def start(self) -> None:
        if self._engine is not None or self._state == "starting":
            return
        self._state = "starting"
        self._log.restore_into(self._hub)
        try:
            await self._build()
            self._state = "ready"
            if self._failure:
                await self._notice(self._failure, "warning")
        except Exception as exc:  # noqa: BLE001 - offline is a business state, not a crash
            self._state = "failed"
            self._failure = str(exc)
            logger.warning("Python agent could not start: %s", exc)
        logger.info(
            "Python agent %s (session %s)",
            self._state,
            self._engine.session_id if self._engine else None,
        )

    async def _build(self) -> None:
        settings = self._settings
        if settings is None:
            settings = resolve_provider_settings(app_config.load_global_config())
        self._settings = settings
        manifest = registry_manifest(self._library_root)
        if self._invoker is None:
            self._invoker = CapabilityInvoker(self._backend_url, manifest.token_path)
        store = ConversationStore(self._library_root / "agent" / CONVERSATION_FILENAME)
        self._stores = AgentStores(
            memory=MemoryStore(self._library_root / "agent" / "memory"),
            work_state=WorkStateStore(self._library_root / "agent" / "work_state.json"),
            goals=GoalStore(self._library_root / "agent" / "goals.json"),
            skills=SkillLibrary(SOURCE_ROOT / "docs" / "skills"),
            conversation=store,
        )
        toolset = await self._build_toolset(settings, manifest)
        session = self._load_or_create(store, settings)
        self._engine = self._create_engine(settings, toolset, session)
        self._failure = toolset.capability_error

    async def _build_toolset(self, settings: ProviderSettings, manifest: Any) -> Any:
        if self._invoker is None or self._stores is None:
            msg = "The agent toolset needs the capability invoker and stores."
            raise RuntimeError(msg)
        toolset = await build_toolset(
            self._invoker,
            workspace=self._workspace,
            human=self,
            manifest=manifest,
        )
        register_state_tools(toolset.box, self._stores)
        research = ResearchRunner(
            settings=settings,
            invoker=self._invoker,
            manifest=manifest,
            workspace=self._workspace,
            model=self._model,
        )
        register_research(toolset.box, research)
        try:
            catalog = SubagentCatalog.load(
                self._library_root.joinpath(*SUBAGENT_PRESET_PARTS)
            )
        except (OSError, ValueError) as exc:
            logger.warning("Subagent presets could not be loaded: %s", exc)
            catalog = SubagentCatalog.builtin()
        subagent = SubagentRunner(
            settings=settings,
            invoker=self._invoker,
            manifest=manifest,
            workspace=self._workspace,
            model=self._model,
            catalog=catalog,
            progress=self._subagent_progress,
        )
        register_subagent(toolset.box, subagent)
        self._toolset = toolset
        return toolset

    def _create_engine(
        self, settings: ProviderSettings, toolset: Any, session: Any
    ) -> AgentEngine:
        stores = self._stores
        if stores is None:
            msg = "The agent engine needs initialized stores."
            raise RuntimeError(msg)
        base_prompt = build_system_prompt(
            tool_summary=toolset.box.summary(),
            workspace=str(self._workspace),
            capability_error=toolset.capability_error,
        )

        def instructions(_ctx: Any) -> str:
            return compose_system_prompt(base_prompt, stores)

        agent, runner = create_agent(
            settings,
            toolset.box,
            instructions,
            model=self._model,
        )
        return AgentEngine(
            agent=agent,
            runner=runner,
            session=session,
            store=stores.conversation,
            workspace=self._workspace,
            context_window=settings.context_window,
            max_tokens=settings.max_tokens,
        )

    async def apply_settings(self) -> str:
        """Apply a saved model profile to the live engine.

        A turn in flight keeps the old model until it settles; the next idle
        moment rebuilds the agent/toolset with the current settings file.
        """
        if self._state in ("offline", "failed"):
            self._settings = None
            await self.start()
            return "applied" if self._state == "ready" else "failed"
        if self._state == "starting":
            self._reload_requested = True
            return "pending"
        if self._busy:
            self._reload_requested = True
            return "pending"
        return await self._reload_engine()

    async def _reload_engine(self) -> str:
        engine = self._engine
        if engine is None or self._invoker is None or self._stores is None:
            return "offline"
        try:
            settings = resolve_provider_settings(app_config.load_global_config())
            manifest = registry_manifest(self._library_root)
            toolset = await self._build_toolset(settings, manifest)
            session = engine.session
            new_engine = self._create_engine(settings, toolset, session)
            session.model = settings.model
            session.provider = settings.provider
            self._stores.conversation.save(session)
            self._settings = settings
            self._engine = new_engine
            self._reload_requested = False
            await self._notice(f"Model switched to {settings.model}.", "info")
            return "applied"
        except Exception as exc:  # noqa: BLE001 - keep the working engine on a bad profile
            self._reload_requested = False
            self._failure = str(exc)
            logger.warning("Model settings could not be applied: %s", exc)
            await self._notice(f"Model settings could not be applied: {exc}", "warning")
            return "failed"

    def _load_or_create(
        self, store: ConversationStore, settings: ProviderSettings
    ) -> Any:
        legacy = self._library_root / "agent" / LEGACY_SESSIONS_DIR
        if not store.path.exists():
            try:
                if store.migrate_legacy(legacy):
                    logger.info(
                        "Migrated the newest legacy session into conversation.json"
                    )
            except OSError as exc:
                logger.warning("Could not migrate legacy sessions: %s", exc)
        try:
            return store.load_or_create(
                title="New conversation",
                model=settings.model,
                provider=settings.provider,
            )
        except (OSError, ValueError) as exc:
            logger.warning("Could not resume the conversation: %s", exc)
            quarantined = store.quarantine()
            if quarantined is not None:
                logger.warning("Moved corrupt conversation to %s", quarantined)
            return store.load_or_create(
                title="New conversation",
                model=settings.model,
                provider=settings.provider,
            )

    async def stop(self) -> None:
        task = self._turn_task
        self._turn_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        for future in list(self._pending.values()):
            if not future.done():
                future.set_result(None)
        self._pending.clear()
        self._pending_rows.clear()
        if self._invoker is not None:
            await self._invoker.aclose()
            self._invoker = None
        self._engine = None
        self._stores = None
        self._state = "offline"
        self._busy = False

    # ------------------------------------------------------------------
    # snapshot / actions
    # ------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        engine = self._engine
        return {
            "engine": self._state,
            "session_id": engine.session_id if engine else None,
            "title": engine.title if engine else None,
            "model": self._settings.model if self._settings else None,
            "thinking_level": None,
            "busy": self._busy,
            "last_seq": self._hub.last_seq,
            "pending_interrupts": [
                {
                    "interrupt_id": row["interrupt_id"],
                    "ui": row["ui"],
                    "asked_at": row["asked_at"],
                }
                for row in self._pending_rows
            ],
            "goal": (
                goal_snapshot(self._stores.goals.active())
                if self._stores is not None and self._stores.goals.active() is not None
                else None
            ),
            "steering": engine.pending_steering() if engine else [],
            "follow_up": engine.pending_follow_up() if engine else [],
        }

    async def send(self, action: SessionAction) -> None:
        engine = self._engine
        if engine is None or not self.running:
            msg = "The Python agent is not running, so this action has no recipient."
            raise ConflictError(msg, detail=self._state)
        if isinstance(action, contract.PromptAction):
            images = tuple(
                ImagePart(mime_type=image.mime_type, data_base64=image.data_base64)
                for image in action.images
            )
            if self._busy:
                if images:
                    msg = (
                        "Images can only be sent with a new turn, not a steering "
                        "message. Wait for the current turn to settle."
                    )
                    raise ConflictError(msg, detail="busy")
                engine.steer(action.text)
                await self._emit_queue()
            else:
                self._start_turn(action.text, images)
            return
        if isinstance(action, contract.SteerAction):
            engine.steer(action.text)
            await self._emit_queue()
            return
        if isinstance(action, contract.FollowUpAction):
            engine.follow_up(action.text)
            await self._emit_queue()
            return
        if isinstance(action, contract.AbortAction):
            engine.abort()
            return
        if isinstance(action, contract.InterruptResponseAction):
            self._answer_interrupt(action)
            return
        msg = "Unsupported session action."
        raise ConflictError(msg, detail=action.type)

    def _start_turn(self, text: str, images: tuple[ImagePart, ...] = ()) -> None:
        engine = self._engine
        if engine is None:
            return
        self._turn_counter += 1
        self._current_turn_id = f"turn-{self._log.last_seq}-{self._turn_counter}"
        self._busy = True
        self._turn_task = asyncio.create_task(self._run_turn(text, images))

    async def _run_turn(self, text: str, images: tuple[ImagePart, ...] = ()) -> None:
        engine = self._engine
        if engine is None:
            return
        try:
            await engine.run_turn(text, self._on_update, images)
        finally:
            self._busy = False
            if self._state == "ready":
                follow = engine.take_follow_up()
                if follow:
                    self._start_turn(follow)
                elif self._reload_requested:
                    await self._reload_engine()
                await self._emit_queue()

    # ------------------------------------------------------------------
    # engine updates -> contract events
    # ------------------------------------------------------------------

    async def _on_update(  # noqa: C901 - one branch per engine update kind
        self, update: Any
    ) -> None:
        if isinstance(update, TextDelta):
            self._publish(
                "delta",
                message_id=self._message_id(update.message_id),
                channel=update.channel,
                text=update.text,
            )
            return
        if isinstance(update, MessageCompleted):
            transform = self._linkify_output if update.role == "assistant" else None
            parts = [
                contract_part(part, text_transform=transform) for part in update.parts
            ]
            self._publish(
                "message_end",
                message_id=self._message_id(update.message_id),
                role=update.role,
                parts=[part.model_dump(mode="json") for part in parts],
            )
            if update.role == "user":
                # A queued steer is now a real user message; clear the composer's
                # pending list instead of waiting for the next state refresh.
                await self._emit_queue()
            return
        if isinstance(update, ToolCallStarted):
            self._publish(
                "tool_call",
                call_id=update.call_id,
                tool=update.tool,
                args=update.arguments,
            )
            return
        if isinstance(update, ToolCallCompleted):
            payload = update.payload
            truncated = update.truncated
            if not payload_within_limit(payload):
                payload = None
                truncated = True
                await self._notice(
                    f"{update.tool} returned a payload above the event limit; "
                    "the tool row keeps only the model-visible text.",
                    "warning",
                )
            goal_event = (
                payload.get("goal_event") if isinstance(payload, dict) else None
            )
            if isinstance(goal_event, dict):
                payload = {
                    key: value for key, value in payload.items() if key != "goal_event"
                }
            self._publish(
                "tool_result",
                call_id=update.call_id,
                ok=update.ok,
                payload=payload,
                truncated=truncated,
                duration_ms=update.duration_ms,
            )
            if isinstance(goal_event, dict):
                self._publish("goal", **goal_event)
            return
        if isinstance(update, EvidenceFound):
            self._publish("evidence_ref", evidence_id=update.evidence_id)
            return
        if isinstance(update, Notice):
            await self._notice(update.message, update.level)
            return
        if isinstance(update, Compaction):
            self._publish(
                "compaction",
                status=update.status,
                reason=update.reason,
                tokens_before=update.tokens_before,
                tokens_after=update.tokens_after,
            )
            return
        if isinstance(update, InterruptAsked):
            self._publish(
                "interrupt",
                interrupt_id=update.interrupt_id,
                ui=update.spec.model_dump(mode="json"),
            )
            return
        if isinstance(update, InterruptResolved):
            self._publish(
                "interrupt_resolved",
                interrupt_id=update.interrupt_id,
                answer=update.answer,
                cancelled=update.cancelled,
                expired=update.expired,
            )
            return
        if isinstance(update, TurnFailed):
            self._publish(
                "error",
                code=update.code,
                message=update.message,
                call_id=None,
            )
            return
        if isinstance(update, TurnSettled):
            self._busy = False
            usage = update.usage
            self._publish(
                "settled",
                turn_id=self._current_turn_id or update.turn_id,
                aborted=update.aborted,
                usage=(
                    {
                        "input_tokens": usage.input_tokens,
                        "output_tokens": usage.output_tokens,
                        "total_tokens": usage.total_tokens,
                        "context_tokens": usage.context_tokens,
                        "context_window": usage.context_window,
                        "duration_ms": usage.duration_ms,
                    }
                    if usage is not None
                    else None
                ),
            )
            return
        logger.debug("Unhandled engine update: %s", type(update).__name__)

    def _publish(self, kind: str, **fields: Any) -> contract.AgentEvent:
        event = contract.AgentEvent.model_validate(
            {
                "seq": self._log.next_seq,
                "ts": datetime.now(UTC),
                "kind": kind,
                **fields,
            }
        )
        self._hub.publish(event)
        self._log.append(event)
        return event

    def _subagent_progress(self, progress: SubagentProgress) -> None:
        """UI-only child status; it never enters the model's message history."""
        self._publish(
            "subagent",
            run_id=progress.run_id,
            call_id=progress.call_id,
            preset=progress.preset,
            scope=progress.scope,
            phase=progress.phase,
            step=progress.step,
            tool=progress.tool,
            detail=progress.detail,
            elapsed_ms=progress.elapsed_ms,
            answer_chars=progress.answer_chars,
        )

    async def _notice(self, message: str, level: str = "info") -> None:
        self._publish("notice", message=message, level=level)

    async def _emit_queue(self) -> None:
        engine = self._engine
        if engine is None:
            return
        self._publish(
            "queue_pending",
            steering=engine.pending_steering(),
            follow_up=engine.pending_follow_up(),
        )

    def _linkify_output(self, text: str) -> str:
        """Resolve the model's markers against this session's evidence index."""
        evidence = self._toolset.evidence if self._toolset is not None else None
        return linkify_workbench_markdown(text, evidence)

    def _message_id(self, engine_id: str) -> str:
        existing = self._message_ids.get(engine_id)
        if existing is not None:
            return existing
        self._message_counter += 1
        # Prefix with the event-log high-water mark: a restarted host must not
        # reuse an id the replayed ring still carries.
        value = f"m-{self._log.last_seq}-{self._message_counter}"
        self._message_ids[engine_id] = value
        return value

    # ------------------------------------------------------------------
    # human channel
    # ------------------------------------------------------------------

    async def ask(self, spec: contract.InterruptSpec) -> str | bool | None:
        if not self.running:
            return None
        self._interrupt_counter += 1
        interrupt_id = f"i-{self._interrupt_counter}"
        future: asyncio.Future[str | bool | None] = (
            asyncio.get_running_loop().create_future()
        )
        self._pending[interrupt_id] = future
        self._pending_rows.append(
            {
                "interrupt_id": interrupt_id,
                "ui": spec.model_dump(mode="json"),
                "asked_at": datetime.now(UTC),
            }
        )
        await self._on_update(InterruptAsked(interrupt_id=interrupt_id, spec=spec))
        expired = False
        try:
            if spec.timeout_ms:
                answer = await asyncio.wait_for(future, timeout=spec.timeout_ms / 1000)
            else:
                answer = await future
        except TimeoutError:
            expired = True
            answer = None
        finally:
            self._pending.pop(interrupt_id, None)
            self._pending_rows = [
                row for row in self._pending_rows if row["interrupt_id"] != interrupt_id
            ]
        await self._on_update(
            InterruptResolved(
                interrupt_id=interrupt_id,
                answer=answer,
                cancelled=answer is None and not expired,
                expired=expired,
            )
        )
        return answer

    def _answer_interrupt(self, action: contract.InterruptResponseAction) -> None:
        future = self._pending.pop(action.interrupt_id, None)
        if future is None or future.done():
            msg = "No open question has that id."
            raise ConflictError(msg, detail=action.interrupt_id)
        self._pending_rows = [
            row
            for row in self._pending_rows
            if row["interrupt_id"] != action.interrupt_id
        ]
        future.set_result(None if action.cancelled else action.answer)


__all__ = [
    "PythonAgentSession",
    "agent_env",
    "backend_url_from_env",
    "registry_manifest",
]
