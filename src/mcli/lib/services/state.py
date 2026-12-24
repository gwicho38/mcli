"""Service state persistence for mcli.

Stores per-service state as JSON files in ~/.mcli/services/state/<name>.json.
"""

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from mcli.lib.logger.logger import get_logger
from mcli.lib.paths import get_services_state_dir

logger = get_logger(__name__)


@dataclass
class ServiceState:
    """Persistent state for a managed service."""

    name: str
    status: str = "stopped"  # stopped | running | restarting | failed | unknown
    pid: Optional[int] = None
    started_at: Optional[str] = None
    stopped_at: Optional[str] = None
    restart_count: int = 0
    last_health_check: Optional[str] = None
    health_status: Optional[str] = None  # healthy | unhealthy | unknown
    config: Optional[dict] = field(default_factory=dict)
    create_time: Optional[float] = None  # psutil create_time() of the started process
    supervisor_pid: Optional[int] = None  # Set only while a restart policy is applied
    supervisor_create_time: Optional[float] = None


def _state_path(name: str) -> Path:
    """Get the state file path for a service."""
    return get_services_state_dir() / f"{name}.json"


def load_state(name: str) -> Optional[ServiceState]:
    """Load service state from disk."""
    path = _state_path(name)
    if not path.exists():
        return None
    try:
        with open(path) as f:
            data = json.load(f)
        return ServiceState(**data)
    except Exception as e:
        logger.error(f"Failed to load state for {name}: {e}")
        return None


def _replace(source: Path, target: Path, attempts: int = 10) -> None:
    """Move *source* over *target*. Windows refuses while a reader has *target* open."""
    for remaining in reversed(range(attempts)):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if not remaining:
                raise
            time.sleep(0.05)


def save_state(state: ServiceState) -> bool:
    """Save service state to disk.

    The replace is atomic: the supervisor writes while other mcli processes read.
    """
    path = _state_path(state.name)
    try:
        tmp_path = path.with_suffix(".tmp")
        with open(tmp_path, "w") as f:
            json.dump(asdict(state), f, indent=2)
        _replace(tmp_path, path)
        return True
    except Exception as e:
        logger.error(f"Failed to save state for {state.name}: {e}")
        return False


def remove_state(name: str) -> bool:
    """Remove service state from disk."""
    path = _state_path(name)
    try:
        if path.exists():
            path.unlink()
        return True
    except Exception as e:
        logger.error(f"Failed to remove state for {name}: {e}")
        return False


def list_states() -> list[ServiceState]:
    """List all persisted service states."""
    states = []
    state_dir = get_services_state_dir()
    for path in sorted(state_dir.glob("*.json")):
        state = load_state(path.stem)
        if state:
            states.append(state)
    return states
