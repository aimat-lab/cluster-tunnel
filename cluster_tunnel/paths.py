"""Filesystem locations for ctun (config + cache dirs)."""

from __future__ import annotations

from pathlib import Path

from appdirs import user_cache_dir, user_config_dir

from cluster_tunnel import constants, wsl


def default_config_dir() -> Path:
    """The config dir for new installs, with no author folder on Windows."""
    return Path(user_config_dir(constants.APP_NAME, appauthor=False))


def legacy_config_dir() -> Path:
    """The config dir 0.5.0 and earlier used (differs from the default on Windows only)."""
    return Path(user_config_dir(constants.APP_NAME, constants.LEGACY_APP_AUTHOR))


def using_legacy_dirs() -> bool:
    """True if an existing install still lives in the legacy author folder.

    The legacy folder is used only while the default one does not exist, so a
    new folder always wins. Config and cache follow the same decision, so they
    never end up split across the two locations.
    """
    legacy = legacy_config_dir()
    return legacy != default_config_dir() and legacy.is_dir() and not default_config_dir().exists()


def config_dir() -> Path:
    """~/.config/cluster-tunnel (XDG-aware); on Windows, the one in WSL."""
    if wsl.enabled():
        return wsl.home() / ".config" / constants.APP_NAME
    return local_config_dir()


def cache_dir() -> Path:
    """~/.cache/cluster-tunnel (XDG-aware); on Windows, the one in WSL."""
    if wsl.enabled():
        return wsl.home() / ".cache" / constants.APP_NAME
    return local_cache_dir()


def local_config_dir() -> Path:
    """The config dir on this side of WSL, which ctun 0.10 and older used on Windows."""
    if using_legacy_dirs():
        return legacy_config_dir()
    return default_config_dir()


def local_cache_dir() -> Path:
    """The cache dir on this side of WSL, which ctun 0.10 and older used on Windows."""
    if using_legacy_dirs():
        return Path(user_cache_dir(constants.APP_NAME, constants.LEGACY_APP_AUTHOR))
    return Path(user_cache_dir(constants.APP_NAME, appauthor=False))


def socket_dir() -> Path:
    """Where SSH ControlMaster sockets live (default; overridable in config)."""
    return cache_dir() / "sockets"


def sessions_dir() -> Path:
    """Internal per-cluster session state (start time, limit)."""
    return cache_dir() / "sessions"


def cmdlog_dir() -> Path:
    """Temporary per-cluster command log (commands only; cleared on logout)."""
    return cache_dir() / "cmdlog"


def budget_dir() -> Path:
    """Per-cluster budget scripts, alongside the config file."""
    return config_dir() / "budget"


def ensure_runtime_dirs() -> None:
    """Create the cache-backed runtime directories if they don't exist yet."""
    socket_dir().mkdir(parents=True, exist_ok=True)
    sessions_dir().mkdir(parents=True, exist_ok=True)
    cmdlog_dir().mkdir(parents=True, exist_ok=True)
