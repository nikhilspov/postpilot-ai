"""Cross-platform discovery for FFmpeg and FFprobe executables with Windows Registry PATH fallback."""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import sys


@dataclass(frozen=True)
class ExecutableResolution:
    """Resolved executable location and diagnostic metadata."""

    name: str
    path: str | None
    available: bool
    source: str  # 'explicit_env' | 'path' | 'windows_registry_path' | 'missing' | 'invalid_explicit_env'
    diagnostic: str | None = None


def _windows_registry_search_path() -> str:
    """Read User & System PATH from the Windows Registry plus standard WinGet links dir."""
    if sys.platform != "win32":
        return ""

    import winreg

    entries: list[str] = []
    locations = [
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
    ]
    for root, subkey in locations:
        try:
            with winreg.OpenKey(root, subkey) as key:
                raw_val, _ = winreg.QueryValueEx(key, "Path")
                for part in str(raw_val).split(";"):
                    cleaned = os.path.expandvars(part.strip().strip('"'))
                    if cleaned and cleaned not in entries:
                        entries.append(cleaned)
        except OSError:
            continue

    local_app_data = os.getenv("LOCALAPPDATA", "").strip()
    if local_app_data:
        winget_links = str(Path(local_app_data) / "Microsoft" / "WinGet" / "Links")
        if winget_links not in entries:
            entries.append(winget_links)

    return os.pathsep.join(entries)


def _resolve_explicit_path(binary_name: str, explicit_value: str) -> str | None:
    """Validate an explicit executable path or directory containing the executable."""
    expanded = os.path.expandvars(explicit_value.strip().strip('"'))
    candidate = Path(expanded)

    if candidate.is_dir():
        found = shutil.which(binary_name, path=str(candidate))
        return str(Path(found).resolve()) if found else None

    if candidate.is_file():
        return str(candidate.resolve())

    if sys.platform == "win32" and not candidate.suffix:
        exe_candidate = candidate.with_suffix(".exe")
        if exe_candidate.is_file():
            return str(exe_candidate.resolve())

    # Also allow bare command names passed in the env var if resolvable on PATH
    if not any(sep in expanded for sep in ("/", "\\")):
        found = shutil.which(expanded)
        return str(Path(found).resolve()) if found else None

    return None


def resolve_executable(
    binary_name: str,
    *,
    explicit_value: str = "",
    env_var_name: str = "",
) -> ExecutableResolution:
    """Resolve an external media executable via explicit env var, process PATH, or Windows Registry PATH."""
    cleaned_explicit = explicit_value.strip()
    if cleaned_explicit:
        resolved = _resolve_explicit_path(binary_name, cleaned_explicit)
        if resolved:
            return ExecutableResolution(
                name=binary_name,
                path=resolved,
                available=True,
                source="explicit_env",
            )
        return ExecutableResolution(
            name=binary_name,
            path=None,
            available=False,
            source="invalid_explicit_env",
            diagnostic=(
                f"{env_var_name or binary_name} is set to '{cleaned_explicit}', "
                f"but no valid {binary_name} executable was found there."
            ),
        )

    on_path = shutil.which(binary_name)
    if on_path:
        return ExecutableResolution(
            name=binary_name,
            path=str(Path(on_path).resolve()),
            available=True,
            source="path",
        )

    if sys.platform == "win32":
        reg_path = _windows_registry_search_path()
        if reg_path:
            on_reg = shutil.which(binary_name, path=reg_path)
            if on_reg:
                return ExecutableResolution(
                    name=binary_name,
                    path=str(Path(on_reg).resolve()),
                    available=True,
                    source="windows_registry_path",
                )

    hint_var = env_var_name or f"{binary_name.upper()}_PATH"
    return ExecutableResolution(
        name=binary_name,
        path=None,
        available=False,
        source="missing",
        diagnostic=(
            f"{binary_name} was not found on PATH. Install FFmpeg, restart your terminal/IDE "
            f"to refresh PATH, or set {hint_var} in backend/.env."
        ),
    )
