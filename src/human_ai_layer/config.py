"""Layered environment / .env configuration loader with platform detection."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import platform

from .protocol import PrivacyTier


def load_dotenv(path: Path) -> None:
    """Minimal stdlib .env loader (does not overwrite existing environment vars)."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class AppConfig:
    host: str = "127.0.0.1"
    port: int = 8787
    poll_seconds: float = 2.0
    data_dir: Path = Path(".hal_data")
    watch_dirs: tuple[Path, ...] = ()
    enable_clipboard: bool = True
    enable_window: bool = True
    enable_power: bool = True
    enable_toast: bool = True
    enable_audio_ptt: bool = True
    enable_ambient_vad: bool = False
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    ollama_host: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.2:3b"
    openai_compat_base_url: str = ""
    openai_compat_api_key: str = ""
    openai_compat_model: str = ""
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-4-20250514"
    anthropic_base_url: str = "https://api.anthropic.com/v1/messages"
    mcp_http_url: str = ""
    mcp_api_key: str = ""
    mcp_stdio_cmd: str = ""
    mcp_default_tool: str = ""
    mcp_allow_local_only: bool = True
    model_order: tuple[str, ...] = ("ollama", "gemini", "anthropic", "openai_compat", "mcp")
    default_privacy: PrivacyTier = PrivacyTier.CLOUD_REDACTED
    os_name: str = field(default_factory=platform.system)
    machine_arch: str = field(default_factory=platform.machine)
    compact_seconds: float = 15.0

    @property
    def is_windows(self) -> bool:
        return self.os_name.lower() == "windows"

    @property
    def is_arm64(self) -> bool:
        return self.machine_arch.lower() in {"arm64", "aarch64"}

    @property
    def db_path(self) -> Path:
        return self.data_dir / "common_ground.db"

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> AppConfig:
        load_dotenv(env_file or Path(".env"))
        watch_raw = os.environ.get("HAL_WATCH_DIRS", "").strip()
        sep = ";" if platform.system().lower() == "windows" else ":"
        watch_dirs = tuple(
            Path(p.strip()).expanduser()
            for p in watch_raw.split(sep)
            if p.strip()
        )
        order_raw = os.environ.get("HAL_MODEL_ORDER", "ollama,gemini,anthropic,openai_compat,mcp")
        model_order = tuple(x.strip().lower() for x in order_raw.split(",") if x.strip())

        priv_raw = os.environ.get("HAL_DEFAULT_PRIVACY", "cloud_redacted").strip().lower()
        try:
            default_privacy = PrivacyTier(priv_raw)
        except ValueError:
            default_privacy = PrivacyTier.LOCAL_ONLY

        return cls(
            host=os.environ.get("HAL_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=int(os.environ.get("HAL_PORT", "8787")),
            poll_seconds=max(0.25, float(os.environ.get("HAL_POLL_SECONDS", "2.0"))),
            data_dir=Path(os.environ.get("HAL_DATA_DIR", ".hal_data")),
            watch_dirs=watch_dirs,
            enable_clipboard=_env_bool("HAL_ENABLE_CLIPBOARD", True),
            enable_window=_env_bool("HAL_ENABLE_WINDOW", True),
            enable_power=_env_bool("HAL_ENABLE_POWER", True),
            enable_toast=_env_bool("HAL_ENABLE_TOAST", True),
            enable_audio_ptt=_env_bool("HAL_ENABLE_AUDIO_PTT", True),
            enable_ambient_vad=_env_bool("HAL_ENABLE_AMBIENT_VAD", False),
            gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
            gemini_model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip(),
            ollama_host=os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/"),
            ollama_model=os.environ.get("OLLAMA_MODEL", "llama3.2:3b").strip(),
            openai_compat_base_url=os.environ.get("OPENAI_COMPAT_BASE_URL", "").rstrip("/"),
            openai_compat_api_key=os.environ.get("OPENAI_COMPAT_API_KEY", "").strip(),
            openai_compat_model=os.environ.get("OPENAI_COMPAT_MODEL", "").strip(),
            anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", "").strip(),
            anthropic_model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-20250514").strip(),
            anthropic_base_url=os.environ.get(
                "ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1/messages"
            ).strip(),
            mcp_http_url=os.environ.get("HAL_MCP_HTTP_URL", "").strip(),
            mcp_api_key=os.environ.get("HAL_MCP_API_KEY", "").strip(),
            mcp_stdio_cmd=os.environ.get("HAL_MCP_STDIO_CMD", "").strip(),
            mcp_default_tool=os.environ.get("HAL_MCP_DEFAULT_TOOL", "").strip(),
            mcp_allow_local_only=_env_bool("HAL_MCP_ALLOW_LOCAL_ONLY", True),
            model_order=model_order or ("ollama", "gemini", "anthropic", "openai_compat", "mcp"),
            default_privacy=default_privacy,
            compact_seconds=max(0.0, float(os.environ.get("HAL_COMPACT_SECONDS", "15.0"))),
        )
