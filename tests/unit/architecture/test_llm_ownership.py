"""Guard the provider boundary: the Python agent uses the wire protocol, not an SDK.

The agent owns the chat call now: PydanticAI is the runtime and
``foundation/llm/model.py`` builds the endpoint. PydanticAI may use the OpenAI
SDK internally; our source must not import a vendor chat SDK directly, so this
guard scans every module under ``src/mbforge/``. ``TODO/INDEX.md`` ("LLM
ownership") states the rule; ``test_layer_boundaries.py`` cannot enforce it,
because a client may be imported by *any* layer, including ``foundation``. The
``server/agent_host/`` test keeps a violation naming the agent host rather than
"somewhere in src".
"""

from __future__ import annotations

import ast
from pathlib import Path

_SOURCE_ROOT = Path(__file__).parents[3] / "src" / "mbforge"
_AGENT_HOST_ROOT = _SOURCE_ROOT / "server" / "agent_host"
_LOCAL_INFERENCE_ROOT = _SOURCE_ROOT / "foundation" / "inference"

#: Vendor chat-SDK roots, matched on the import root so ``openai`` also covers
#: ``openai.azure`` and ``from openai.types import ...``. PydanticAI is the one
#: sanctioned provider runtime; importing a vendor SDK directly is what this
#: file forbids. ``httpx``/``aiohttp`` are deliberately absent -- the backend
#: calls its own loopback routes, and that is networking, not provider access.
_PROVIDER_SDK_ROOTS: tuple[str, ...] = (
    "openai",
    "anthropic",
    "litellm",
    "mistralai",
    "genai",
    "generativeai",
    "ollama",
    "cohere",
    "zhipuai",
    "dashscope",
    "ark",
    "volcenginesdkarkruntime",
    "azure.ai.inference",
    "google.ai",
    "groq",
    "together",
    "boto3.bedrock",
)


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def _provider_imports(root: Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        for imported in _imports(path):
            if any(
                imported == banned or imported.startswith(f"{banned}.")
                for banned in _PROVIDER_SDK_ROOTS
            ):
                violations.append(f"{path}: {imported}")
    return violations


def test_no_module_under_src_imports_a_provider_sdk() -> None:
    assert _provider_imports(_SOURCE_ROOT) == []


def test_local_inference_is_not_flagged_as_a_provider() -> None:
    """Positive control: MolDetv2-FT, MolParser-Mobile-V2, RapidOCR and Hiro-Layout
    are local inference and must stay importable, so an over-broad edit to the
    forbidden set breaks here instead of silently banning the model backends."""
    assert _LOCAL_INFERENCE_ROOT.is_dir()
    assert {"moldet_v2_ft.py", "molparser.py", "hiro_layout.py"} <= {
        path.name for path in _LOCAL_INFERENCE_ROOT.rglob("*.py")
    }
    assert _provider_imports(_LOCAL_INFERENCE_ROOT) == []


def test_agent_host_imports_no_provider_sdk() -> None:
    """The agent host streams chat completions over ``httpx``; a vendor SDK
    appearing here is always a mistake."""
    assert _AGENT_HOST_ROOT.is_dir()
    assert _provider_imports(_AGENT_HOST_ROOT) == []
