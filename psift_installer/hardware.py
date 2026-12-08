"""Hardware, GPU VRAM, WSL2, and systemd detection for SIFT / Linux hosts."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


WSL_NVIDIA_SMI_PATHS = (
    "/usr/lib/wsl/lib/nvidia-smi",
    "/usr/bin/nvidia-smi",
)


@dataclass(frozen=True)
class GpuDevice:
    name: str
    vram_mib: int
    vendor: str = "nvidia"

    @property
    def vram_gb(self) -> float:
        return round(self.vram_mib / 1024.0, 2)


@dataclass(frozen=True)
class HardwareInfo:
    gpus: tuple[GpuDevice, ...] = field(default_factory=tuple)
    total_vram_gb: float = 0.0
    system_ram_gb: float = 0.0
    is_wsl2: bool = False
    has_systemd: bool = False
    nvidia_smi_path: Optional[str] = None
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def effective_memory_gb(self) -> float:
        """GPU-first memory metric for model sizing; falls back to system RAM on CPU-only hosts."""
        return self.total_vram_gb if self.total_vram_gb > 0 else self.system_ram_gb

    @property
    def compute_mode(self) -> str:
        return "gpu" if self.total_vram_gb > 0 else "cpu"

    def to_dict(self) -> dict:
        return {
            "gpus": [{"name": g.name, "vram_mib": g.vram_mib, "vram_gb": g.vram_gb, "vendor": g.vendor} for g in self.gpus],
            "total_vram_gb": self.total_vram_gb,
            "system_ram_gb": self.system_ram_gb,
            "effective_memory_gb": self.effective_memory_gb,
            "compute_mode": self.compute_mode,
            "is_wsl2": self.is_wsl2,
            "has_systemd": self.has_systemd,
            "nvidia_smi_path": self.nvidia_smi_path,
            "warnings": list(self.warnings),
        }


def find_nvidia_smi(
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    exists_fn: Callable[[str], bool] = lambda p: os.path.isfile(p) and os.access(p, os.X_OK),
) -> Optional[str]:
    """Locate nvidia-smi on standard PATH or WSL2's driver passthrough path."""
    found = which_fn("nvidia-smi")
    if found:
        return found
    for candidate in WSL_NVIDIA_SMI_PATHS:
        if exists_fn(candidate):
            return candidate
    return None


def detect_wsl2(
    env: Optional[dict[str, str]] = None,
    read_text_fn: Optional[Callable[[str], str]] = None,
    exists_fn: Callable[[str], bool] = os.path.exists,
) -> bool:
    """Detect whether the current Linux environment is running inside WSL2."""
    env_map = env if env is not None else os.environ
    if env_map.get("WSL_DISTRO_NAME") or env_map.get("WSL_INTEROP"):
        return True
    if exists_fn("/proc/sys/fs/binfmt_misc/WSLInterop"):
        return True
    reader = read_text_fn or (lambda p: Path(p).read_text(encoding="utf-8", errors="ignore"))
    try:
        proc_version = reader("/proc/version").lower()
        return "microsoft" in proc_version and "wsl" in proc_version
    except OSError:
        return False


def detect_systemd(
    exists_fn: Callable[[str], bool] = os.path.exists,
    read_text_fn: Optional[Callable[[str], str]] = None,
) -> bool:
    """Return True only when systemd is actively PID 1 (not merely installed)."""
    if not exists_fn("/run/systemd/system"):
        return False
    reader = read_text_fn or (lambda p: Path(p).read_text(encoding="utf-8", errors="ignore"))
    try:
        comm = reader("/proc/1/comm").strip()
        return comm == "systemd"
    except OSError:
        return True


def parse_meminfo_gb(meminfo_text: str) -> float:
    """Parse MemTotal from /proc/meminfo into GiB."""
    match = re.search(r"^MemTotal:\s+(\d+)\s+kB", meminfo_text, re.MULTILINE)
    if not match:
        return 0.0
    kib = int(match.group(1))
    return round(kib / (1024.0 * 1024.0), 2)


def parse_nvidia_smi_csv(stdout: str) -> list[GpuDevice]:
    """Parse `nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits` output."""
    devices: list[GpuDevice] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line or "," not in line:
            continue
        name, mem_str = line.rsplit(",", 1)
        mem_clean = mem_str.strip()
        if not mem_clean.isdigit():
            continue
        devices.append(GpuDevice(name=name.strip(), vram_mib=int(mem_clean), vendor="nvidia"))
    return devices


def detect_hardware(
    run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    read_text_fn: Optional[Callable[[str], str]] = None,
    exists_fn: Callable[[str], bool] = os.path.exists,
    is_exec_fn: Optional[Callable[[str], bool]] = None,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    env: Optional[dict[str, str]] = None,
) -> HardwareInfo:
    """Probe GPU VRAM, system RAM, WSL2 status, and systemd availability."""
    reader = read_text_fn or (lambda p: Path(p).read_text(encoding="utf-8", errors="ignore"))
    exec_check = is_exec_fn or (lambda p: os.path.isfile(p) and os.access(p, os.X_OK))
    warnings: list[str] = []

    is_wsl2 = detect_wsl2(env=env, read_text_fn=reader, exists_fn=exists_fn)
    has_systemd = detect_systemd(exists_fn=exists_fn, read_text_fn=reader)

    try:
        ram_gb = parse_meminfo_gb(reader("/proc/meminfo"))
    except OSError:
        ram_gb = 0.0

    if is_wsl2:
        warnings.append(
            "WSL2 detected: /proc/meminfo reflects WSL2's capped VM memory rather than total physical host RAM."
        )
        if not has_systemd:
            warnings.append(
                "WSL2 without active systemd: psift launcher will manage `ollama serve` directly with context env vars."
            )

    smi_path = find_nvidia_smi(which_fn=which_fn, exists_fn=exec_check)
    gpus: list[GpuDevice] = []
    if smi_path:
        try:
            proc = run_fn(
                [smi_path, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                gpus = parse_nvidia_smi_csv(proc.stdout)
            elif proc.stderr:
                warnings.append(f"nvidia-smi returned code {proc.returncode}: {proc.stderr.strip()}")
        except (OSError, subprocess.SubprocessError) as exc:
            warnings.append(f"Failed to run nvidia-smi ({smi_path}): {exc}")
    elif is_wsl2:
        warnings.append(
            "No nvidia-smi found in PATH or /usr/lib/wsl/lib/nvidia-smi; falling back to CPU/RAM tier."
        )

    total_vram_gb = round(sum(g.vram_mib for g in gpus) / 1024.0, 2) if gpus else 0.0
    if total_vram_gb == 0.0 and ram_gb > 0:
        warnings.append("No GPU VRAM detected; model sizing falls back to system RAM (CPU inference is significantly slower).")

    return HardwareInfo(
        gpus=tuple(gpus),
        total_vram_gb=total_vram_gb,
        system_ram_gb=ram_gb,
        is_wsl2=is_wsl2,
        has_systemd=has_systemd,
        nvidia_smi_path=smi_path,
        warnings=tuple(warnings),
    )
