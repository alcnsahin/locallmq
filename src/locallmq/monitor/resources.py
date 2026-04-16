"""System resource monitoring for macOS Apple Silicon.

Tracks RAM usage, CPU load, and thermal state to make
resource-aware scheduling decisions.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import subprocess
from dataclasses import dataclass, field
from enum import Enum
from time import time

import psutil

logger = logging.getLogger("locallmq.monitor")


class ThermalState(str, Enum):
    """macOS thermal pressure levels."""

    NOMINAL = "nominal"
    MODERATE = "moderate"
    HEAVY = "heavy"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


@dataclass
class SystemMetrics:
    """Snapshot of current system resource state."""

    # Memory
    memory_total_gb: float = 0.0
    memory_used_gb: float = 0.0
    memory_available_gb: float = 0.0
    memory_percent: float = 0.0

    # CPU
    cpu_percent: float = 0.0
    cpu_count: int = 0

    # Thermal
    thermal_state: ThermalState = ThermalState.UNKNOWN

    # Meta
    timestamp: float = field(default_factory=time)

    @property
    def is_memory_ok(self) -> bool:
        """Check if memory usage is below threshold."""
        from locallmq.config import settings

        return self.memory_percent < settings.memory_pressure_threshold

    @property
    def is_thermal_ok(self) -> bool:
        """Check if thermal state allows inference."""
        return self.thermal_state in (ThermalState.NOMINAL, ThermalState.MODERATE)

    @property
    def can_accept_work(self) -> bool:
        """Combined readiness check."""
        return self.is_memory_ok and self.is_thermal_ok


class ResourceMonitor:
    """Continuously monitors system resources on macOS."""

    def __init__(self) -> None:
        self._metrics = SystemMetrics()
        self._running = False
        self._task: asyncio.Task | None = None
        self._is_macos = platform.system() == "Darwin"

    @property
    def metrics(self) -> SystemMetrics:
        """Get latest metrics snapshot."""
        return self._metrics

    def _read_thermal_state(self) -> ThermalState:
        """Read macOS thermal pressure via pmset."""
        if not self._is_macos:
            return ThermalState.NOMINAL

        try:
            result = subprocess.run(
                ["pmset", "-g", "therm"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            output = result.stdout.lower()
            if "cpu_speed_limit" in output:
                # Parse the speed limit — lower values mean more throttling
                for line in output.splitlines():
                    if "cpu_speed_limit" in line:
                        try:
                            speed = int(line.strip().split()[-1])
                            if speed >= 90:
                                return ThermalState.NOMINAL
                            elif speed >= 70:
                                return ThermalState.MODERATE
                            elif speed >= 50:
                                return ThermalState.HEAVY
                            else:
                                return ThermalState.CRITICAL
                        except (ValueError, IndexError):
                            pass
            return ThermalState.NOMINAL
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return ThermalState.UNKNOWN

    def _collect_metrics(self) -> SystemMetrics:
        """Collect a single metrics snapshot."""
        mem = psutil.virtual_memory()
        cpu = psutil.cpu_percent(interval=None)

        return SystemMetrics(
            memory_total_gb=round(mem.total / (1024**3), 2),
            memory_used_gb=round(mem.used / (1024**3), 2),
            memory_available_gb=round(mem.available / (1024**3), 2),
            memory_percent=round(mem.percent, 1),
            cpu_percent=round(cpu, 1),
            cpu_count=psutil.cpu_count() or 1,
            thermal_state=self._read_thermal_state(),
        )

    async def _monitor_loop(self) -> None:
        """Background monitoring loop — updates every 3 seconds."""
        # Initialize CPU measurement baseline
        psutil.cpu_percent(interval=None)

        while self._running:
            try:
                # Run blocking I/O in thread to avoid blocking the event loop
                loop = asyncio.get_running_loop()
                self._metrics = await loop.run_in_executor(
                    None, self._collect_metrics
                )
            except Exception as e:
                logger.warning(f"Resource monitoring error: {e}")

            await asyncio.sleep(3)

    async def start(self) -> None:
        """Start background monitoring."""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._monitor_loop())
        logger.info("Resource monitor started")

    async def stop(self) -> None:
        """Stop background monitoring."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Resource monitor stopped")


# Singleton instance
resource_monitor = ResourceMonitor()
