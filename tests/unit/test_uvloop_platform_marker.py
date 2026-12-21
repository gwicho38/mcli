"""uvloop does not build on Windows, so every uvloop dependency must exclude win32.

Without the marker, `uv tool install mcli-framework` fails on Windows.
"""

import re
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    import tomli as tomllib

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
WIN32_EXCLUDED = re.compile(r"sys_platform\s*!=\s*['\"]win32['\"]")


def _all_dependency_specs(data: dict) -> list[str]:
    project = data.get("project", {})
    specs = list(project.get("dependencies", []))
    for group in project.get("optional-dependencies", {}).values():
        specs.extend(group)
    for group in data.get("dependency-groups", {}).values():
        specs.extend(s for s in group if isinstance(s, str))
    return specs


def test_uvloop_dependencies_exclude_windows():
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    uvloop_specs = [
        s for s in _all_dependency_specs(data) if s.strip().lower().startswith("uvloop")
    ]
    assert uvloop_specs, "expected at least one uvloop dependency"
    missing = [s for s in uvloop_specs if not WIN32_EXCLUDED.search(s)]
    assert not missing, f"uvloop specs without a win32 exclusion marker: {missing}"
