"""Conservative local Linux process proof; no signals, probes, or DB access."""
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID
import errno
import os


@dataclass(frozen=True)
class ProcessIdentity:
    instance_id: UUID
    host_id: UUID
    boot_id: UUID
    os_pid: int
    start_ticks: int


class LocalProcessVerifier:
    """host_id must be the separately pinned, trusted identity of THIS host.

    proc_root injection is for isolated tests; production adapters use /proc.
    Unreadable/ambiguous proc state is unknown, never dead. This verifies the
    registered process; the executor contract also prohibits escaping children
    or detached socket owners. Recovery does not kill any process.
    """
    def __init__(self, host_id: UUID, *, proc_root=Path('/proc'), pidfd_open=None):
        self.host_id, self.proc = host_id, Path(proc_root)
        self.pidfd_open = pidfd_open or getattr(os, "pidfd_open", None)

    def prove_dead(self, identity: ProcessIdentity):
        if identity.host_id != self.host_id or identity.os_pid <= 0 or identity.start_ticks <= 0:
            return None
        try:
            boot = UUID((self.proc / 'sys/kernel/random/boot_id').read_text().strip())
            if boot == identity.boot_id:
                try:
                    stat = (self.proc / str(identity.os_pid) / 'stat').read_text()
                except FileNotFoundError:
                    # Missing PID is meaningful only if proc itself is readable.
                    if not (self.proc / 'self/stat').is_file() or self.pidfd_open is None:
                        return None
                    # hidepid/LSM may hide a live PID from procfs. A native
                    # pidfd lookup (no signal) must independently prove ESRCH.
                    try:
                        fd = self.pidfd_open(identity.os_pid, 0)
                    except ProcessLookupError as exc:
                        if exc.errno != errno.ESRCH:
                            return None
                    except OSError:
                        return None
                    else:
                        os.close(fd)
                        return None
                else:
                    suffix = stat[stat.rindex(')') + 2:].split()
                    if int(stat.split(' ', 1)[0]) != identity.os_pid or int(suffix[19]) <= 0:
                        return None
                    if int(suffix[19]) == identity.start_ticks:
                        return None  # Includes zombies: conservative until reaped.
            return dict(instance_id=str(identity.instance_id), host_id=str(identity.host_id),
                        boot_id=str(identity.boot_id), os_pid=identity.os_pid,
                        start_ticks=identity.start_ticks, owner_verified_dead=True)
        except (OSError, ValueError, IndexError):
            return None
