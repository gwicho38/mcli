"""mcli must install on Windows.

uvloop has no Windows build ("RuntimeError: uvloop does not support Windows at the
moment"), so an unconditional uvloop dependency made `uv tool install mcli-framework`
fail on Windows and left no mcli at all. The code already imports uvloop inside a
guard (mcli.lib.performance.uvloop_config), so the dependency only needs a marker.
"""

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib
from pathlib import Path

from packaging.requirements import Requirement

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def _requirements():
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    return [Requirement(r) for r in data["project"]["dependencies"]]


def test_uvloop_is_not_required_on_windows():
    uvloop = [r for r in _requirements() if r.name == "uvloop"]
    assert uvloop, "uvloop dependency expected"
    for req in uvloop:
        assert req.marker is not None, "uvloop needs an environment marker"
        assert not req.marker.evaluate({"sys_platform": "win32", "platform_system": "Windows"})
        assert req.marker.evaluate({"sys_platform": "darwin", "platform_system": "Darwin"})
        assert req.marker.evaluate({"sys_platform": "linux", "platform_system": "Linux"})
