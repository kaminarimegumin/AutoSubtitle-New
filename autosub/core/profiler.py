# -*- coding: utf-8 -*-
"""Lightweight runtime & resource profiler (wall time, RSS RAM, CPU %, optional GPU VRAM, model size)."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Iterable

import psutil


def measure_model_disk_mb(paths: Iterable[str | Path]) -> float:
    """Return total disk size in MB for all existing model/dict files."""
    total_bytes = 0
    seen: set[Path] = set()
    for p in paths:
        if not p:
            continue
        pp = Path(p)
        if pp in seen:
            continue
        seen.add(pp)
        if pp.exists() and pp.is_file():
            total_bytes += pp.stat().st_size
    return round(total_bytes / (1024.0 * 1024.0), 2)


def _query_gpu_vram_mb(pid: int) -> tuple[float, float]:
    """Return (proc_vram_mb, total_used_mb) from nvidia-smi, or (0.0, 0.0) if unavailable."""
    proc_mb = 0.0
    total_mb = 0.0
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    try:
        out_tot = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            text=True,
            timeout=2.0,
            creationflags=flags,
            stderr=subprocess.DEVNULL,
        )
        first = out_tot.strip().splitlines()[0].strip() if out_tot.strip() else ""
        if first and first.isdigit():
            total_mb = float(first)
    except Exception:
        return 0.0, 0.0

    try:
        out_p = subprocess.check_output(
            ["nvidia-smi", "--query-compute-apps=pid,used_gpu_memory", "--format=csv,noheader,nounits"],
            text=True,
            timeout=2.0,
            creationflags=flags,
            stderr=subprocess.DEVNULL,
        )
        for line in out_p.strip().splitlines():
            parts = [s.strip() for s in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit() and int(parts[0]) == pid:
                try:
                    proc_mb += float(parts[1])
                except ValueError:
                    pass
    except Exception:
        pass
    return proc_mb, total_mb


class ResourceMonitor:
    """Context manager sampling process RSS RAM, CPU%, and optional GPU VRAM in a daemon thread."""

    def __init__(self, track_gpu: bool = False, sample_interval_sec: float = 0.05, gpu_interval_sec: float = 0.25):
        self.track_gpu = bool(track_gpu)
        self.sample_interval_sec = max(0.02, float(sample_interval_sec))
        self.gpu_interval_sec = max(0.10, float(gpu_interval_sec))
        self._proc = psutil.Process(os.getpid())
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0 = 0.0
        self._t1 = 0.0
        self.base_rss_mb = 0.0
        self.peak_rss_mb = 0.0
        self._cpu_samples: list[float] = []
        self._gpu_base_total_mb = 0.0
        self.peak_proc_vram_mb = 0.0
        self.peak_gpu_delta_mb = 0.0

    def _sample_loop(self) -> None:
        last_gpu_t = 0.0
        while not self._stop.is_set():
            try:
                rss = self._proc.memory_info().rss / (1024.0 * 1024.0)
                if rss > self.peak_rss_mb:
                    self.peak_rss_mb = rss
                cpu = self._proc.cpu_percent(interval=None)
                if cpu >= 0.0:
                    self._cpu_samples.append(cpu)
            except Exception:
                pass
            if self.track_gpu:
                now = time.perf_counter()
                if now - last_gpu_t >= self.gpu_interval_sec:
                    last_gpu_t = now
                    proc_mb, tot_mb = _query_gpu_vram_mb(self._proc.pid)
                    if proc_mb > self.peak_proc_vram_mb:
                        self.peak_proc_vram_mb = proc_mb
                    delta_mb = max(0.0, tot_mb - self._gpu_base_total_mb)
                    if delta_mb > self.peak_gpu_delta_mb:
                        self.peak_gpu_delta_mb = delta_mb
            self._stop.wait(self.sample_interval_sec)

    def __enter__(self) -> "ResourceMonitor":
        self._stop.clear()
        self._cpu_samples.clear()
        self.peak_proc_vram_mb = 0.0
        self.peak_gpu_delta_mb = 0.0
        try:
            self.base_rss_mb = self._proc.memory_info().rss / (1024.0 * 1024.0)
            self.peak_rss_mb = self.base_rss_mb
            # Prime psutil CPU counter
            self._proc.cpu_percent(interval=None)
        except Exception:
            self.base_rss_mb = 0.0
            self.peak_rss_mb = 0.0
        if self.track_gpu:
            proc_mb, tot_mb = _query_gpu_vram_mb(self._proc.pid)
            self._gpu_base_total_mb = tot_mb
            self.peak_proc_vram_mb = proc_mb
        self._t0 = time.perf_counter()
        self._thread = threading.Thread(target=self._sample_loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        # Final sample to catch end-of-run peak
        try:
            rss = self._proc.memory_info().rss / (1024.0 * 1024.0)
            if rss > self.peak_rss_mb:
                self.peak_rss_mb = rss
        except Exception:
            pass
        if self.track_gpu:
            proc_mb, tot_mb = _query_gpu_vram_mb(self._proc.pid)
            if proc_mb > self.peak_proc_vram_mb:
                self.peak_proc_vram_mb = proc_mb
            delta_mb = max(0.0, tot_mb - self._gpu_base_total_mb)
            if delta_mb > self.peak_gpu_delta_mb:
                self.peak_gpu_delta_mb = delta_mb
        self._t1 = time.perf_counter()

    def summary(self) -> dict:
        wall = max(0.0, self._t1 - self._t0) if self._t1 >= self._t0 else 0.0
        avg_cpu = sum(self._cpu_samples) / len(self._cpu_samples) if self._cpu_samples else 0.0
        peak_cpu = max(self._cpu_samples) if self._cpu_samples else 0.0
        peak_vram = max(self.peak_proc_vram_mb, self.peak_gpu_delta_mb) if self.track_gpu else 0.0
        return {
            "wall_sec": round(wall, 2),
            "base_rss_mb": round(self.base_rss_mb, 1),
            "peak_rss_mb": round(self.peak_rss_mb, 1),
            "delta_rss_mb": round(max(0.0, self.peak_rss_mb - self.base_rss_mb), 1),
            "avg_cpu_pct": round(avg_cpu, 1),
            "peak_cpu_pct": round(peak_cpu, 1),
            "avg_equiv_cores": round(avg_cpu / 100.0, 2),
            "peak_vram_mb": round(peak_vram, 1) if self.track_gpu else 0.0,
            "proc_vram_mb": round(self.peak_proc_vram_mb, 1) if self.track_gpu else 0.0,
            "gpu_delta_vram_mb": round(self.peak_gpu_delta_mb, 1) if self.track_gpu else 0.0,
        }
