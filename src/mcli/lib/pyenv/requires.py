"""Classify ``@requires`` tokens into install actions.

This is the only place that decides what a token means. Installers run the
plan. They do not classify again.
"""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass

PEP503_SEPARATOR = "[-_.]+"
SYS_PREFIX = "sys"
TOOL_PREFIX = "tool"
LIBRARY_PREFIXES = frozenset({"pip", "pypi"})
UNMANAGED_PREFIXES = frozenset(
    {"sys", "npm", "npx", "brew", "apt", "apt-get", "gem", "cargo", "go"}
)
ARGV_REJECTED_CHARS = "@/\\|&$`\n"
PREFIX_PATTERN = re.compile(r"^([A-Za-z][A-Za-z0-9-]*):(.*)$")
SPEC_PATTERN = re.compile(
    r"^(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)"
    r"(?P<extras>\[[A-Za-z0-9._-]+\])?"
    r"(?P<specs>(?:\s*(?:==|!=|<=|>=|~=|<|>)\s*[A-Za-z0-9.*+!_-]+)*)"
    r"$"
)

REASON_SYS = "sys"
REASON_FOREIGN = "foreign"
REASON_MARKER = "marker"
REASON_PROSE = "prose"
REASON_SKIP = "skip"
REASON_UNSAFE = "unsafe"
REASON_BAD_SPEC = "bad_spec"
REASON_UNKNOWN_PREFIX = "unknown_prefix"
REASON_LIBRARY = "library"
REASON_EXPLICIT_TOOL = "explicit_tool"
REASON_NAME_MATCH = "name_match"


class RequirementAction(enum.Enum):
    """What an installer may do with one token."""

    TOOL = "tool"
    LIBRARY = "library"
    UNMANAGED = "unmanaged"
    REJECTED = "rejected"


@dataclass(frozen=True)
class ClassifiedRequirement:
    """One token after classification.

    ``spec`` is the text an installer would pass to uv, with the prefix
    removed. It is None when nothing is installed. ``name`` is the
    distribution name only.
    """

    token: str
    action: RequirementAction
    spec: str | None
    name: str | None
    reason: str


@dataclass(frozen=True)
class BootstrapPlan:
    """The install decision for one command."""

    items: tuple[ClassifiedRequirement, ...]
    warnings: tuple[str, ...]

    @property
    def rejected(self) -> tuple[ClassifiedRequirement, ...]:
        """Tokens that must stop the command before any install."""
        return tuple(item for item in self.items if item.action is RequirementAction.REJECTED)

    @property
    def tools(self) -> tuple[ClassifiedRequirement, ...]:
        """Tokens that ask for ``uv tool install``."""
        return tuple(item for item in self.items if item.action is RequirementAction.TOOL)

    @property
    def libraries(self) -> tuple[ClassifiedRequirement, ...]:
        """Tokens that ask for ``uv pip install``."""
        return tuple(item for item in self.items if item.action is RequirementAction.LIBRARY)


def normalize_package_name(name: str) -> str:
    """Return the PEP 503 form of a distribution name."""
    return re.sub(PEP503_SEPARATOR, "-", name).lower()


def spec_is_pinned(spec: str) -> bool:
    """True when the spec carries a version comparator.

    A PATH hit does not satisfy a pin. The tool installer uses this to
    decide whether ``which`` may skip ``uv tool install``.
    """
    match = SPEC_PATTERN.fullmatch(spec.strip())
    if match is None:
        return False
    return bool(match.group("specs"))


def build_bootstrap_plan(
    requires: list[str] | None,
    *,
    command_name: str,
    language: str,
) -> BootstrapPlan:
    """Map each ``@requires`` token to one installer action.

    ``language`` is the value from script language detection. Only
    ``python`` treats a bare package spec as a library. Every other
    language installs a bare spec only when its PEP 503 name is the
    command name.
    """
    classified = [_classify(token, command_name, language) for token in _tokens(requires)]
    items, warnings = _dedupe(classified)
    return BootstrapPlan(items=tuple(items), warnings=tuple(warnings))


def _tokens(requires: list[str] | None) -> list[str]:
    if not requires:
        return []
    tokens: list[str] = []
    for req in requires:
        for part in str(req).split(","):
            part = part.strip()
            if part:
                tokens.append(part)
    return tokens


def _classify(token: str, command_name: str, language: str) -> ClassifiedRequirement:
    prefix = _split_prefix(token)
    if prefix is not None and prefix[0] in UNMANAGED_PREFIXES:
        reason = REASON_SYS if prefix[0] == SYS_PREFIX else REASON_FOREIGN
        return _plain(token, RequirementAction.UNMANAGED, reason)
    if ";" in token:
        return _plain(token, RequirementAction.UNMANAGED, REASON_MARKER)
    if prefix is not None and prefix[0] in LIBRARY_PREFIXES:
        return _classify_install(token, prefix[1], RequirementAction.LIBRARY, REASON_LIBRARY)
    if prefix is not None and prefix[0] == TOOL_PREFIX:
        return _classify_install(token, prefix[1], RequirementAction.TOOL, REASON_EXPLICIT_TOOL)
    return _classify_bare(token, command_name, language, prefix)


def _classify_install(
    token: str,
    remainder: str,
    action: RequirementAction,
    reason: str,
) -> ClassifiedRequirement:
    text = remainder.strip()
    if _argv_unsafe(text, remainder=True):
        return _plain(token, RequirementAction.REJECTED, REASON_UNSAFE)
    parsed = _parse_spec(text)
    if parsed is None:
        return _plain(token, RequirementAction.REJECTED, REASON_BAD_SPEC)
    return ClassifiedRequirement(
        token=token,
        action=action,
        spec=text,
        name=parsed,
        reason=reason,
    )


def _classify_bare(
    token: str,
    command_name: str,
    language: str,
    prefix: tuple[str, str] | None,
) -> ClassifiedRequirement:
    if _argv_unsafe(token, remainder=False):
        return _plain(token, RequirementAction.REJECTED, REASON_UNSAFE)
    if prefix is not None:
        return _plain(token, RequirementAction.REJECTED, REASON_UNKNOWN_PREFIX)
    name = _parse_spec(token)
    if name is None:
        return _plain(token, RequirementAction.UNMANAGED, REASON_PROSE)
    if language == "python":
        return ClassifiedRequirement(
            token=token,
            action=RequirementAction.LIBRARY,
            spec=token,
            name=name,
            reason=REASON_LIBRARY,
        )
    if normalize_package_name(name) == normalize_package_name(command_name):
        return ClassifiedRequirement(
            token=token,
            action=RequirementAction.TOOL,
            spec=token,
            name=name,
            reason=REASON_NAME_MATCH,
        )
    return ClassifiedRequirement(
        token=token,
        action=RequirementAction.UNMANAGED,
        spec=None,
        name=name,
        reason=REASON_SKIP,
    )


def _plain(token: str, action: RequirementAction, reason: str) -> ClassifiedRequirement:
    return ClassifiedRequirement(
        token=token,
        action=action,
        spec=None,
        name=None,
        reason=reason,
    )


def _split_prefix(token: str) -> tuple[str, str] | None:
    match = PREFIX_PATTERN.fullmatch(token)
    if match is None:
        return None
    return match.group(1), match.group(2)


def _parse_spec(text: str) -> str | None:
    match = SPEC_PATTERN.fullmatch(text)
    if match is None:
        return None
    return match.group("name")


def _argv_unsafe(text: str, *, remainder: bool) -> bool:
    """Reject text that must not become a uv argument.

    A foreign prefix is classified before this runs, so ``@`` and ``/``
    inside ``npm:`` or ``go:`` are not rejected. A space is not rejected.
    One colon in a bare token is an unknown prefix, not this check. A
    colon in a prefix remainder is the token's second colon.
    """
    if any(char in text for char in ARGV_REJECTED_CHARS):
        return True
    colons = text.count(":")
    if remainder:
        return colons >= 1
    return colons >= 2


def _dedupe(
    items: list[ClassifiedRequirement],
) -> tuple[list[ClassifiedRequirement], list[str]]:
    seen: dict[tuple[RequirementAction, str], str | None] = {}
    kept: list[ClassifiedRequirement] = []
    warnings: list[str] = []
    for item in items:
        if item.name is None:
            kept.append(item)
            continue
        key = (item.action, normalize_package_name(item.name))
        if key not in seen:
            seen[key] = item.spec
            kept.append(item)
            continue
        if item.spec != seen[key]:
            warnings.append(item.token)
    return kept, warnings
