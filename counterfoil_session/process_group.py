"""Signal a child process group that this process created, tolerating an exited group."""

from __future__ import annotations

import os
import signal
import subprocess


def signal_process_group(process: subprocess.Popen, sig: int = signal.SIGKILL) -> None:
    """Send ``sig`` to the group led by ``process``; an already-exited group is not an error.

    The caller must have started ``process`` as a group leader (``start_new_session=True``).
    A group with no members raises ``ProcessLookupError``. macOS instead raises
    ``PermissionError`` while the only remaining member is the leader's unreaped zombie, so
    that case is accepted only once the leader is known to have exited.
    """
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        return
    except PermissionError:
        if process.poll() is None:
            raise
