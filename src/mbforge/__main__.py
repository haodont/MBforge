"""python -m mbforge — start the MBForge web application.

The React frontend at http://<host>:<port>/ is the only official UI.
In dev mode (`--dev`) or when the app is frozen the default browser is
opened automatically unless `--no-browser` is set or `MBFORGE_NO_BROWSER=1`
is exported.
"""

import argparse
import asyncio
import os
import socket
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from mbforge.foundation.logger import get_logger


def _port_in_use(host: str, port: int) -> bool:
    """Probe whether host:port is already bound (any process, any platform)."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1" if host == "localhost" else host, port))
        return False
    except OSError:
        return True
    finally:
        probe.close()


def _replace_existing(host: str, port: int) -> None:
    """Warn when the port is already held; never kill another process here.

    Process ownership lives in the CLI's ``backend.json``: the launcher stops
    only a backend it started (or an explicitly identified stale listener)
    before spawning this process. A blind port kill here could terminate a
    developer's dev server or an unrelated service.
    """
    if _port_in_use(host, port):
        get_logger("mbforge.__main__").warning(
            "Port %d is already in use; refusing to stop the listener from the "
            "server process. Stop it through lifecycle_control or the CLI.",
            port,
        )
    else:
        get_logger("mbforge.__main__").info(
            "No blocking listener found for port %d", port
        )


def _run_doctor(options) -> None:
    """Report the library lock, port state and database file without touching them."""
    import json as _json

    from mbforge.foundation.config import load_global_config
    from mbforge.foundation.layout import LibraryLayout
    from mbforge.server.ingest.worker import is_library_locked
    from mbforge.server.process.filelock import read_lock_holder

    library_root = options.library_root
    if library_root is None:
        cfg = load_global_config()
        library_root = cfg.library_root
    if library_root is None:
        print("Error: no library root configured. Use --library-root.", file=sys.stderr)
        sys.exit(1)

    port = options.port
    holder = read_lock_holder(library_root)
    payload = {
        "library_root": str(library_root),
        "port": port,
        "port_in_use": _port_in_use("127.0.0.1", port),
        "locked": is_library_locked(library_root),
        "lock_holder": (
            {
                "pid": holder.pid,
                "host": holder.host,
                "role": holder.role,
                "legacy": holder.legacy,
            }
            if holder
            else None
        ),
        "database": str(LibraryLayout(library_root).database_path),
    }

    if options.json:
        print(_json.dumps(payload, indent=2))
        return

    print(f"Library root: {library_root}")
    print(f"Port to check: {port} ({'in use' if payload['port_in_use'] else 'free'})")
    print(f"Library lock: {'held' if payload['locked'] else 'free'}")
    if holder:
        print(f"Lock holder: PID {holder.pid} (role={holder.role}, host={holder.host})")
    print(f"Database: {payload['database']}")
    if options.fix:
        print(
            "Orphan reaping is removed: process ownership is recorded in the "
            "CLI's backend.json; use lifecycle_control to stop a backend."
        )


def _run_cleanup(options) -> None:
    """Remove rows whose document is no longer in the registry."""
    import json as _json

    from mbforge.db.sqlite.database import DatabaseManager
    from mbforge.db.sqlite.orphans import reap_orphaned_document_data
    from mbforge.foundation.config import load_global_config

    library_root = options.library_root or load_global_config().library_root
    if library_root is None:
        print("Error: no library root configured. Use --library-root.", file=sys.stderr)
        sys.exit(1)
    root = Path(library_root).expanduser().resolve()
    db = DatabaseManager.get(str(root))
    db.initialize()
    with db.connection() as conn:
        counts = reap_orphaned_document_data(conn)
    removed = {table: count for table, count in counts.items() if count}

    if options.json:
        print(_json.dumps({"library_root": str(root), "removed": removed}, indent=2))
        return
    if not removed:
        print(f"No orphaned rows in {root}")
        return
    print(f"Removed orphaned rows from {root}:")
    for table, count in sorted(removed.items()):
        print(f"  {table}: {count}")


def _default_sar_output(input_path: str) -> str:
    source = Path(input_path).expanduser()
    return str(source.with_name(f"{source.stem}-sar.csv"))


def _write_sar_output(destination: str, content: bytes, *, force: bool) -> None:
    """Write one CSV atomically."""
    target = Path(destination).expanduser()
    if target.exists() and not force:
        raise FileExistsError(f"output already exists: {target} (use --force)")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temp_path = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        if target.exists() and not force:
            raise FileExistsError(f"output already exists: {target} (use --force)")
        os.replace(temp_path, target)
    finally:
        temp_path.unlink(missing_ok=True)


async def _wait_for_ingest(
    library_root: str, doc_id: str, job_id: str | None, timeout_seconds: int
) -> str:
    """Poll the durable job row until it reaches a terminal status."""
    if job_id is None:
        return "done"
    from mbforge.service.use_cases.pipeline import ingest

    deadline = time.monotonic() + timeout_seconds
    status = "pending"
    while True:
        current = await asyncio.to_thread(
            ingest.fetch_doc_status, library_root, doc_id, job_id
        )
        if current:
            status = current
            if current in {"done", "failed", "cancelled"}:
                return current
        if time.monotonic() >= deadline:
            return status
        await asyncio.sleep(1)


def _conversion_paths(
    input_path: str, output_path: str, *, force: bool, timeout_seconds: int
) -> tuple[Path, Path] | None:
    """Validate the file contract before any runtime or model import."""
    source = Path(input_path).expanduser()
    if not source.is_file():
        print(f"error: input PDF not found: {source}", file=sys.stderr)
        return None
    if source.suffix.lower() != ".pdf":
        print(f"error: input must be a .pdf: {source}", file=sys.stderr)
        return None
    if output_path == "-":
        print("error: -o - is not supported; pass a file path", file=sys.stderr)
        return None
    destination = Path(output_path).expanduser()
    if destination.exists() and not force:
        print(
            f"error: output already exists: {destination} (use --force)",
            file=sys.stderr,
        )
        return None
    if destination.resolve() == source.resolve():
        print("error: output must differ from the input PDF", file=sys.stderr)
        return None
    if timeout_seconds < 0:
        print("error: --timeout must be >= 0", file=sys.stderr)
        return None
    return source, destination


def _run_pdf_to_csv(
    *,
    input_path: str,
    output_path: str,
    library_root: str | None,
    metric: str,
    target: str,
    include_unmeasured: bool,
    timeout_seconds: int,
    force: bool,
) -> int:
    """Run one PDF through the normal queue and write its SAR CSV.

    The CLI uses the same composition root and durable worker as the server.
    If a server already owns the library lock, its worker claims the enqueued
    job; this process only polls the row, so the command works with either a
    running or stopped web app.
    """
    paths = _conversion_paths(
        input_path,
        output_path,
        force=force,
        timeout_seconds=timeout_seconds,
    )
    if paths is None:
        return 2
    source, _destination = paths

    from mbforge.db.sqlite.database import DatabaseManager
    from mbforge.db.sqlite.repositories import create_repositories
    from mbforge.foundation.config import load_global_config
    from mbforge.foundation.errors import MBForgeError
    from mbforge.foundation.paths import SOURCE_ROOT
    from mbforge.server.ingest import worker
    from mbforge.server.runtime_provider import create_runtime_provider
    from mbforge.service.pipeline.runtime import create_pipeline_runtime
    from mbforge.service.ports import (
        configure_pipeline_runtime,
        configure_repository_factory,
        configure_runtime_provider,
    )
    from mbforge.service.use_cases.documents.library import LibraryStore
    from mbforge.service.use_cases.documents.sar_export import build_sar_csv
    from mbforge.service.use_cases.pipeline import ingest

    configure_repository_factory(create_repositories)
    configure_runtime_provider(create_runtime_provider())
    configure_pipeline_runtime(create_pipeline_runtime())

    configured = load_global_config().library_root
    root = str(
        Path(library_root).expanduser().resolve()
        if library_root
        else Path(configured).expanduser().resolve()
        if configured
        else (Path(SOURCE_ROOT) / "library").resolve()
    )
    Path(root).mkdir(parents=True, exist_ok=True)

    async def _convert():
        DatabaseManager.get(root).initialize()
        try:
            document = await asyncio.to_thread(
                LibraryStore.get(root).add_document, source
            )
            job_id = await asyncio.to_thread(
                ingest.current_job_id, root, document.doc_id
            )
            if document.status != "ready":
                active = await asyncio.to_thread(
                    ingest.active_job_id, root, document.doc_id
                )
                if active is not None:
                    job_id = active
                else:
                    enqueued = await ingest.enqueue(root, document.doc_id)
                    job_id = enqueued.job_id
                print(
                    f"queued {document.doc_id} (job {job_id}); waiting...",
                    file=sys.stderr,
                )
                status = await _wait_for_ingest(
                    root, document.doc_id, job_id, timeout_seconds
                )
                if status in {"failed", "cancelled"}:
                    logs = await asyncio.to_thread(
                        ingest.fetch_doc_logs, root, document.doc_id, 20
                    )
                    print(
                        f"error: pipeline {status} for {document.doc_id}",
                        file=sys.stderr,
                    )
                    for row in logs[-10:]:
                        print(f"  {row.get('message', '')}", file=sys.stderr)
                    return 1
                if status not in {"done", "failed", "cancelled"}:
                    print(
                        f"error: timed out with job {job_id} still {status}; "
                        "run the command again after it finishes",
                        file=sys.stderr,
                    )
                    return 1
            result = await asyncio.to_thread(
                build_sar_csv,
                root,
                document.doc_id,
                metric=metric,
                target=target,
                include_unmeasured=include_unmeasured,
            )
            _write_sar_output(output_path, result.content, force=force)
            print(
                f"wrote {result.row_count} rows / {result.molecule_count} molecules "
                f"({result.unmeasured} unmeasured) to {output_path}",
                file=sys.stderr,
            )
            return 0
        finally:
            worker.stop_queue_worker(root)
            try:
                from mbforge.server.process import orchestrate_shutdown

                await orchestrate_shutdown(timeout=30.0)
            except Exception:  # noqa: BLE001 - process exit is the final cleanup
                pass

    try:
        return asyncio.run(_convert())
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except FileExistsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except MBForgeError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int | None:
    """Start the MBForge web application or run a diagnostic command."""
    from mbforge.foundation.paths import DEFAULT_BACKEND_PORT

    parser = argparse.ArgumentParser(
        description="Start MBForge, or convert a PDF to a SAR CSV with -i/-o."
    )
    subparsers = parser.add_subparsers(dest="command")

    # --- doctor subcommand ---
    doctor_parser = subparsers.add_parser(
        "doctor", help="diagnose process, port, and lock state"
    )
    doctor_parser.add_argument(
        "--fix", action="store_true", help="legacy flag; reports the CLI stop path"
    )
    doctor_parser.add_argument(
        "--json", action="store_true", help="output results as JSON"
    )
    doctor_parser.add_argument(
        "--library-root",
        default=None,
        help="library root to inspect (defaults to configured root)",
    )
    doctor_parser.add_argument(
        "--port",
        type=int,
        default=os.environ.get("MBFORGE_PORT", DEFAULT_BACKEND_PORT),
        help="port to check for listeners",
    )

    # --- cleanup subcommand ---
    cleanup_parser = subparsers.add_parser(
        "cleanup",
        help="remove rows left behind by an earlier document delete",
    )
    cleanup_parser.add_argument(
        "--library-root",
        default=None,
        help="library root to clean (defaults to configured root)",
    )
    cleanup_parser.add_argument(
        "--json", action="store_true", help="output results as JSON"
    )

    # --- legacy positional args (start server) ---
    parser.add_argument("--host", default=os.environ.get("MBFORGE_HOST", "127.0.0.1"))
    parser.add_argument(
        "--port",
        type=int,
        default=os.environ.get("MBFORGE_PORT", DEFAULT_BACKEND_PORT),
    )
    parser.add_argument(
        "--dev", action="store_true", help="enable developer browser auto-open"
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="disable browser auto-open"
    )
    parser.add_argument(
        "--replace-existing",
        action="store_true",
        help="warn when the port is already held (never kills a process)",
    )
    parser.add_argument("-i", "--input", help="PDF to convert to a SAR CSV")
    parser.add_argument(
        "-o",
        "--output",
        help="CSV destination; defaults to <input>-sar.csv",
    )
    parser.add_argument(
        "--library-root", help="library root for import/processing (default: config)"
    )
    parser.add_argument("--metric", default="", help="keep only this activity metric")
    parser.add_argument(
        "--target", default="", help="keep only readings for this target"
    )
    parser.add_argument(
        "--include-unmeasured",
        action="store_true",
        help="emit structures with no reading for the requested metric",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=1800,
        help="seconds to wait for extraction (default: 1800; 0 checks once)",
    )
    parser.add_argument(
        "--force", action="store_true", help="overwrite an existing output CSV"
    )
    options = parser.parse_args(list(sys.argv[1:] if argv is None else argv))

    # Handle doctor subcommand
    if getattr(options, "command", None) == "doctor":
        _run_doctor(options)
        return None
    if getattr(options, "command", None) == "cleanup":
        _run_cleanup(options)
        return None

    if getattr(options, "input", None):
        output = options.output or _default_sar_output(options.input)
        return _run_pdf_to_csv(
            input_path=options.input,
            output_path=output,
            library_root=options.library_root,
            metric=options.metric,
            target=options.target,
            include_unmeasured=options.include_unmeasured,
            timeout_seconds=options.timeout,
            force=options.force,
        )
    if getattr(options, "output", None):
        parser.error("-o/--output requires -i/--input")

    # Legacy server start path
    if not 1 <= options.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    port = options.port
    host = options.host
    dev_mode = options.dev
    if options.no_browser:
        os.environ["MBFORGE_NO_BROWSER"] = "1"

    # Auto-open the browser in explicit --dev mode (developer experience:
    # don't make `mbforge --dev` require a separate tab-open step), but
    # never if MBFORGE_NO_BROWSER=1 is exported.
    _auto_browser = (
        dev_mode
        and os.environ.get("MBFORGE_NO_BROWSER") != "1"
        and host in ("127.0.0.1", "localhost", "0.0.0.0")
    )
    if _auto_browser:
        import threading
        import time
        import webbrowser

        def _open():
            time.sleep(2)
            url = f"http://127.0.0.1:{port}"
            try:
                webbrowser.open(url)
                print(f"\n>>> MBForge running at {url}\n")
            except Exception as exc:  # noqa: BLE001 — browser open is best-effort
                # Browsers on headless/CI hosts reject launching; the app still
                # serves fine, so log instead of raising or silently dropping.
                get_logger("mbforge.__main__").warning(
                    "Could not auto-open browser: %s", exc
                )

        threading.Thread(target=_open, daemon=True).start()

    if options.replace_existing:
        _replace_existing(host, port)
    if _port_in_use(host, port):
        parser.error(
            f"port {port} is already in use; re-run with --replace-existing "
            "to stop the existing MBForge process"
        )

    # The in-process agent calls capabilities over loopback; publish the address
    # the browser actually reached before uvicorn imports the app factory.
    os.environ.setdefault("MBFORGE_BACKEND_PORT", str(port))
    os.environ.setdefault(
        "MBFORGE_BACKEND_HOST", "127.0.0.1" if host == "0.0.0.0" else host
    )

    print(f"MBForge running at http://{host}:{port}", flush=True)

    import uvicorn

    uvicorn.run(
        "mbforge.server.app:app",
        host=host,
        port=port,
        log_level="warning",
    )
    return None


if __name__ == "__main__":
    sys.exit(main())
