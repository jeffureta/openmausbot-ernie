"""Operation ETA estimation, timing calibration, and NDJSON progress reporting."""

from __future__ import annotations

import json
import os
import statistics
import sys
from pathlib import Path
from typing import Any, Optional, TextIO

from erniectrl.config import ErnieConfig

DEFAULT_ETA_THRESHOLD_SECONDS = 10.0

DEFAULT_OPERATION_ESTIMATES: dict[tuple[str, str], float] = {
    ("cached", "local"): 1.0,
    ("account", "cached"): 1.0,
    ("bills", "cached"): 1.0,
    ("usage", "cached"): 1.0,
    ("tariffs", "cached"): 1.0,
    ("perks", "cached"): 1.0,
    ("status", "cached"): 1.0,
    ("account", "api"): 2.0,
    ("bills", "api"): 2.5,
    ("usage", "api"): 3.0,
    ("tariffs", "api"): 2.0,
    ("perks", "api"): 2.0,
    ("status", "api"): 2.0,
    ("sync:all", "api"): 14.0,
    ("account", "browser"): 12.0,
    ("bills", "browser"): 12.0,
    ("usage", "browser"): 12.0,
    ("tariffs", "browser"): 12.0,
    ("perks", "browser"): 12.0,
    ("status", "browser"): 12.0,
    ("sync:all", "browser"): 25.0,
    ("browser-login", "browser"): 60.0,
}

SYNC_ALL_STAGES = ["account", "bills", "usage", "tariffs", "perks"]


class TimingStore:
    """Persists rolling elapsed_ms samples per operation key in <data_dir>/timing.json."""

    def __init__(self, data_dir: Path | str, max_samples: int = 10) -> None:
        self.data_dir = Path(data_dir)
        self.max_samples = max(1, max_samples)
        self.path = self.data_dir / "timing.json"
        self._samples: dict[str, list[int]] = self._load()

    def _load(self) -> dict[str, list[int]]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {
            str(k): [int(v) for v in vals[-self.max_samples :]]
            for k, vals in raw.items()
            if isinstance(vals, list)
        }

    def _save(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._samples, indent=2) + "\n", encoding="utf-8")
        os.chmod(self.path, 0o600)

    def record(self, operation: str, elapsed_ms: int) -> None:
        """Record an elapsed_ms sample for operation and persist with 0o600 permissions."""
        samples = self._samples.setdefault(operation, [])
        samples.append(max(0, int(elapsed_ms)))
        if len(samples) > self.max_samples:
            self._samples[operation] = samples[-self.max_samples :]
        self._save()

    def median_seconds(self, operation: str) -> Optional[float]:
        """Return median duration in seconds for operation, or None if no samples exist."""
        samples = self._samples.get(operation)
        if not samples:
            return None
        return statistics.median(samples) / 1000.0


def _resolve_mode(operation: str, config: ErnieConfig, has_cached_data: bool) -> str:
    if operation == "browser-login":
        return "browser"
    if has_cached_data and operation != "sync":
        return "cached"
    if config.transport in {"api", "browser"}:
        return config.transport
    has_api_creds = bool(
        config.api_key or config.refresh_token or (config.email and config.password)
    )
    if has_api_creds:
        return "api"
    if config.browser_session:
        return "browser"
    return "api"


def estimate_operation(
    operation: str,
    *,
    config: ErnieConfig,
    scope: str = "all",
    has_cached_data: bool = False,
    store: Optional[TimingStore] = None,
) -> dict[str, Any]:
    """Estimate operation duration and whether to announce an ETA."""
    mode = _resolve_mode(operation, config, has_cached_data)
    op_key = f"sync:{scope}" if operation == "sync" else operation
    calibrated_key = f"{op_key}:{mode}"

    raw_seconds: Optional[float] = None
    source = "default"
    if store is not None:
        raw_seconds = store.median_seconds(calibrated_key)
        if raw_seconds is None:
            raw_seconds = store.median_seconds(op_key)
        if raw_seconds is not None:
            source = "calibrated"

    if raw_seconds is None:
        raw_seconds = DEFAULT_OPERATION_ESTIMATES.get((op_key, mode))
    if raw_seconds is None:
        raw_seconds = 12.0 if mode == "browser" else (1.0 if mode == "cached" else 2.5)

    estimated_seconds = int(round(raw_seconds))
    threshold_seconds = float(config.eta_threshold_seconds)
    should_announce = estimated_seconds > threshold_seconds
    eta_text = f"It'll take me about {estimated_seconds} seconds." if should_announce else ""

    if op_key == "sync:all":
        recommended_stages = list(SYNC_ALL_STAGES)
    elif operation == "sync" and scope:
        recommended_stages = [scope]
    else:
        recommended_stages = []

    return {
        "operation": operation,
        "estimated_seconds": estimated_seconds,
        "threshold_seconds": threshold_seconds,
        "should_announce": should_announce,
        "eta_text": eta_text,
        "source": source,
        "recommended_stages": recommended_stages,
    }


class ProgressReporter:
    """Emits single-line NDJSON progress events to stderr when enabled."""

    def __init__(self, enabled: bool = False, stream: Optional[TextIO] = None) -> None:
        self.enabled = enabled
        self.stream = stream if stream is not None else sys.stderr

    def emit(
        self,
        stage: str,
        step: int,
        total: int,
        message: str,
        elapsed_ms: Optional[int] = None,
    ) -> None:
        """Emit a single-line NDJSON progress event if enabled."""
        if not self.enabled:
            return
        payload: dict[str, Any] = {
            "event": "progress",
            "stage": stage,
            "step": step,
            "total": total,
            "message": message,
        }
        if elapsed_ms is not None:
            payload["elapsed_ms"] = elapsed_ms
        self.stream.write(json.dumps(payload) + "\n")
        self.stream.flush()
