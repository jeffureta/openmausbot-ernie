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
    profile_dir: Optional[Path] = None
    browser_channel: str = "chrome"
    browser_session: bool = False
    eta_threshold_seconds: float = 10.0
    browser_timeout_ms: int = 20_000
    api_base_url: str = "https://api.octopus.energy/v1"
    electricity_mpan: str = ""
    electricity_serial: str = ""
    gas_mprn: str = ""
    gas_serial: str = ""
    dreo_email: str = ""
    dreo_password: str = ""
    dreo_token: str = ""
    dreo_region: str = "EU"
    dreo_transport: str = "auto"

    def __post_init__(self) -> None:
        if isinstance(self.data_dir, str):
            self.data_dir = Path(self.data_dir)
        if isinstance(self.profile_dir, str) and self.profile_dir:
            self.profile_dir = Path(self.profile_dir)
        elif self.profile_dir == "":
            self.profile_dir = None

    @property
    def resolved_profile_dir(self) -> Path:
        """Return explicit profile_dir if set, else <data_dir>/chrome-profile."""
        return self.profile_dir if self.profile_dir is not None else self.data_dir / "chrome-profile"

    @property
    def has_credentials(self) -> bool:
        """Return True if any valid credential set is configured."""
        return bool(
            self.api_key
            or self.refresh_token
            or (self.email and self.password)
            or self.browser_session
        )


def resolve_default_data_dir(
    data_dir: Optional[Path | str] = None,
    env: Optional[Mapping[str, str]] = None,
    *,
    cwd: Optional[Path] = None,
    package_root: Optional[Path] = None,
) -> Path:
    """Resolve the default data directory using 5-level precedence."""
    environ = os.environ if env is None else env
    env_dir = environ.get("ERNIE_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    if data_dir is not None:
        return Path(data_dir)

    cwd_base = cwd if cwd is not None else Path.cwd()
    cwd_data = cwd_base / "data"
    if (cwd_data / "config.json").exists() or (cwd_data / "ernie.db").exists():
        return cwd_data

    pkg_base = package_root if package_root is not None else Path(__file__).resolve().parent.parent
    repo_data = pkg_base / "data"
    if (
        (repo_data / "config.json").exists()
        or (repo_data / "ernie.db").exists()
        or (repo_data / "chrome-profile").exists()
    ):
        return repo_data

    return cwd_data if cwd is not None else Path("./data")


def load_config(
    data_dir: Optional[Path | str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> ErnieConfig:
    """Load config from <data_dir>/config.json and override with ERNIE_* env vars."""
    environ = os.environ if env is None else env
    resolved_dir = resolve_default_data_dir(data_dir=data_dir, env=environ)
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
        profile_dir=(
            Path(environ["ERNIE_PROFILE_DIR"])
            if environ.get("ERNIE_PROFILE_DIR")
            else (Path(str(file_data["profile_dir"])) if file_data.get("profile_dir") else None)
        ),
        browser_channel=str(
            environ.get("ERNIE_BROWSER_CHANNEL") or file_data.get("browser_channel") or "chrome"
        ),
        browser_session=(
            environ.get("ERNIE_BROWSER_SESSION", "").strip().lower() in {"1", "true", "yes"}
            if "ERNIE_BROWSER_SESSION" in environ
            else bool(file_data.get("browser_session", False))
        ),
        eta_threshold_seconds=(
            float(environ["ERNIE_ETA_THRESHOLD_SECONDS"])
            if environ.get("ERNIE_ETA_THRESHOLD_SECONDS")
            else float(file_data.get("eta_threshold_seconds", 10.0))
        ),
        browser_timeout_ms=(
            int(environ["ERNIE_BROWSER_TIMEOUT_MS"])
            if environ.get("ERNIE_BROWSER_TIMEOUT_MS")
            else int(file_data.get("browser_timeout_ms", 20_000))
        ),
        api_base_url=str(
            environ.get("ERNIE_API_BASE_URL")
            or file_data.get("api_base_url")
            or "https://api.octopus.energy/v1"
        ),
        electricity_mpan=str(
            environ.get("ERNIE_ELECTRICITY_MPAN") or file_data.get("electricity_mpan") or ""
        ),
        electricity_serial=str(
            environ.get("ERNIE_ELECTRICITY_SERIAL") or file_data.get("electricity_serial") or ""
        ),
        gas_mprn=str(
            environ.get("ERNIE_GAS_MPRN") or file_data.get("gas_mprn") or ""
        ),
        gas_serial=str(
            environ.get("ERNIE_GAS_SERIAL") or file_data.get("gas_serial") or ""
        ),
        dreo_email=str(
            environ.get("ERNIE_DREO_EMAIL") or file_data.get("dreo_email") or ""
        ),
        dreo_password=str(environ.get("ERNIE_DREO_PASSWORD") or ""),
        dreo_token=str(
            environ.get("ERNIE_DREO_TOKEN") or file_data.get("dreo_token") or ""
        ),
        dreo_region=str(
            environ.get("ERNIE_DREO_REGION") or file_data.get("dreo_region") or "EU"
        ),
        dreo_transport=str(
            environ.get("ERNIE_DREO_TRANSPORT") or file_data.get("dreo_transport") or "auto"
        ),
    )


def save_config(config: ErnieConfig, path: Optional[Path | str] = None) -> Path:
    """Persist config to JSON, creating parent directories and setting 0o600 permissions."""
    target = Path(path) if path is not None else config.data_dir / "config.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(config)
    payload.pop("password", None)
    payload.pop("dreo_password", None)
    payload["data_dir"] = str(config.data_dir)
    payload["profile_dir"] = str(config.profile_dir) if config.profile_dir is not None else None
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(target, 0o600)
    return target
