"""Configuration loading and persistence for erniectrl."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping, Optional


@dataclass
class ErnieConfig:
    """Runtime configuration for erniectrl."""

    api_key: str = ""
    account_number: str = ""
    email: str = ""
    refresh_token: str = ""
    password: str = ""
    transport: str = "auto"
    data_dir: Path = Path("./data")
    chrome_path: Optional[str] = None

    def __post_init__(self) -> None:
        if isinstance(self.data_dir, str):
            self.data_dir = Path(self.data_dir)

    @property
    def has_credentials(self) -> bool:
        """Return True if any valid credential set is configured."""
        return bool(self.api_key or self.refresh_token or (self.email and self.password))


def load_config(
    data_dir: Optional[Path | str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> ErnieConfig:
    """Load config from <data_dir>/config.json and override with ERNIE_* env vars."""
    environ = os.environ if env is None else env
    resolved_dir = Path(
        environ.get("ERNIE_DATA_DIR")
        or (str(data_dir) if data_dir is not None else "./data")
    )
    cfg_path = resolved_dir / "config.json"

    file_data: dict[str, object] = {}
    if cfg_path.exists():
        file_data = json.loads(cfg_path.read_text(encoding="utf-8"))

    return ErnieConfig(
        api_key=str(environ.get("ERNIE_API_KEY") or file_data.get("api_key") or ""),
        account_number=str(
            environ.get("ERNIE_ACCOUNT_NUMBER") or file_data.get("account_number") or ""
        ),
        email=str(environ.get("ERNIE_EMAIL") or file_data.get("email") or ""),
        refresh_token=str(
            environ.get("ERNIE_REFRESH_TOKEN") or file_data.get("refresh_token") or ""
        ),
        password=str(environ.get("ERNIE_PASSWORD") or ""),
        transport=str(
            environ.get("ERNIE_TRANSPORT") or file_data.get("transport") or "auto"
        ),
        data_dir=resolved_dir,
        chrome_path=(
            environ.get("ERNIE_CHROME_PATH")
            or (str(file_data["chrome_path"]) if file_data.get("chrome_path") else None)
        ),
    )


def save_config(config: ErnieConfig, path: Optional[Path | str] = None) -> Path:
    """Persist config to JSON, creating parent directories and setting 0o600 permissions."""
    target = Path(path) if path is not None else config.data_dir / "config.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(config)
    payload.pop("password", None)
    payload["data_dir"] = str(config.data_dir)
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(target, 0o600)
    return target
