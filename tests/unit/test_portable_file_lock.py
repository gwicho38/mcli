"""File locks work on Windows too.

act_lock.py and script_loader.py imported fcntl, which Windows lacks. On Windows
`mcli ci` was missing ("No such command 'ci'"), so every pre-push gate skipped act.
"""

import subprocess
import sys
import textwrap

from mcli.lib.file_lock import try_lock, unlock

HOLDER = textwrap.dedent(
    """
    import os, sys
    from mcli.lib.file_lock import try_lock
    fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)
    print("held" if try_lock(fd) else "busy", flush=True)
    sys.stdin.readline()
    """
)


def test_second_process_cannot_take_held_lock(tmp_path):
    import os

    path = tmp_path / "x.lock"
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        fd = os.open(path, os.O_RDWR | os.O_CREAT)
        try:
            assert try_lock(fd) is False
        finally:
            os.close(fd)
    finally:
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.wait(timeout=10)
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        assert try_lock(fd) is True
        unlock(fd)
    finally:
        os.close(fd)


def test_ci_and_script_loader_import():
    import mcli.lib.script_loader  # noqa: F401
    import mcli.workflow.ci.act_lock  # noqa: F401
