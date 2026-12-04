"""Process support: library lock, background tasks and ordered shutdown.

There is no process registry: a CLI-started backend is recorded in
``{agent_home}/backend.json`` by the launcher, and the optional
``{library_root}/queue.lock`` decides which process may drain one library's
jobs. The lock metadata is informational; it is never used to kill a process.
"""

from mbforge.server.process.filelock import (
    LockHolder,
    LockMeta,
    queue_lock_path,
    read_lock_holder,
    try_lock_existing,
    try_lock_file,
    unlock_file,
)
from mbforge.server.process.shutdown import orchestrate_shutdown
from mbforge.server.process.tasks import (
    TaskHandle,
    TaskManager,
    TaskPool,
    tasks,
)

__all__ = [
    "LockHolder",
    "LockMeta",
    "TaskHandle",
    "TaskManager",
    "TaskPool",
    "orchestrate_shutdown",
    "queue_lock_path",
    "read_lock_holder",
    "tasks",
    "try_lock_existing",
    "try_lock_file",
    "unlock_file",
]
