"""Settings, read from environment variables."""

import os
from pathlib import Path


def vault_dir() -> Path:
    return Path(os.environ.get("PI_CONTEXT_VAULT", "~/PiVault")).expanduser().resolve()


def db_path() -> Path:
    default = "~/.local/share/pi-context/context.db"
    return Path(os.environ.get("PI_CONTEXT_DB", default)).expanduser().resolve()


def server_host() -> str:
    return os.environ.get("PI_CONTEXT_HOST", "127.0.0.1")


def server_port() -> int:
    return int(os.environ.get("PI_CONTEXT_PORT", "8000"))


def allowed_hosts() -> list[str]:
    """Names clients may use to reach the server (checked against the Host header)."""
    raw = os.environ.get("PI_CONTEXT_ALLOWED_HOSTS", "pi-context")
    return [host.strip() for host in raw.split(",") if host.strip()]


def require_outside_vault(path: Path) -> Path:
    """Resolve a path we are about to write, refusing anything inside the vault."""
    resolved = path.expanduser().resolve()
    if resolved.is_relative_to(vault_dir()):
        raise ValueError(f"refusing to write inside the read-only vault: {resolved}")
    return resolved
