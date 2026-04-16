"""Tests for the system resource monitor."""

from __future__ import annotations

import pytest
import pytest_asyncio

from locallmq.monitor.resources import ResourceMonitor, SystemMetrics, ThermalState


# ==========================================================================
# SystemMetrics
# ==========================================================================


class TestSystemMetrics:
    """SystemMetrics data class tests."""

    def test_default_values(self):
        """Default metrics should have zero values."""
        m = SystemMetrics()
        assert m.memory_total_gb == 0.0
        assert m.memory_percent == 0.0
        assert m.thermal_state == ThermalState.UNKNOWN

    def test_memory_ok_under_threshold(self):
        """Memory should be OK when under threshold."""
        m = SystemMetrics(memory_percent=50.0)
        assert m.is_memory_ok is True

    def test_memory_not_ok_over_threshold(self):
        """Memory should not be OK when over threshold (95% in test env)."""
        m = SystemMetrics(memory_percent=96.0)
        assert m.is_memory_ok is False

    def test_thermal_ok_nominal(self):
        """Nominal thermal state should be OK."""
        m = SystemMetrics(thermal_state=ThermalState.NOMINAL)
        assert m.is_thermal_ok is True

    def test_thermal_ok_moderate(self):
        """Moderate thermal state should still be OK."""
        m = SystemMetrics(thermal_state=ThermalState.MODERATE)
        assert m.is_thermal_ok is True

    def test_thermal_not_ok_heavy(self):
        """Heavy thermal state should not be OK."""
        m = SystemMetrics(thermal_state=ThermalState.HEAVY)
        assert m.is_thermal_ok is False

    def test_thermal_not_ok_critical(self):
        """Critical thermal state should not be OK."""
        m = SystemMetrics(thermal_state=ThermalState.CRITICAL)
        assert m.is_thermal_ok is False

    def test_can_accept_work_both_ok(self):
        """Should accept work when both memory and thermal are OK."""
        m = SystemMetrics(
            memory_percent=50.0,
            thermal_state=ThermalState.NOMINAL,
        )
        assert m.can_accept_work is True

    def test_cannot_accept_work_memory_bad(self):
        """Should not accept work when memory is over threshold."""
        m = SystemMetrics(
            memory_percent=96.0,
            thermal_state=ThermalState.NOMINAL,
        )
        assert m.can_accept_work is False

    def test_cannot_accept_work_thermal_bad(self):
        """Should not accept work when thermal is bad."""
        m = SystemMetrics(
            memory_percent=50.0,
            thermal_state=ThermalState.HEAVY,
        )
        assert m.can_accept_work is False

    def test_cannot_accept_work_both_bad(self):
        """Should not accept work when both are bad."""
        m = SystemMetrics(
            memory_percent=96.0,
            thermal_state=ThermalState.CRITICAL,
        )
        assert m.can_accept_work is False


# ==========================================================================
# ThermalState
# ==========================================================================


class TestThermalState:
    """ThermalState enum tests."""

    def test_values(self):
        """All expected thermal states should exist."""
        assert ThermalState.NOMINAL == "nominal"
        assert ThermalState.MODERATE == "moderate"
        assert ThermalState.HEAVY == "heavy"
        assert ThermalState.CRITICAL == "critical"
        assert ThermalState.UNKNOWN == "unknown"

    def test_string_representation(self):
        """Thermal states should be string-compatible."""
        assert str(ThermalState.NOMINAL) == "ThermalState.NOMINAL"
        assert ThermalState.NOMINAL.value == "nominal"


# ==========================================================================
# ResourceMonitor
# ==========================================================================


class TestResourceMonitor:
    """Resource monitor lifecycle tests."""

    @pytest.mark.asyncio
    async def test_start_stop(self):
        """Monitor should start and stop cleanly."""
        monitor = ResourceMonitor()
        await monitor.start()
        assert monitor._running is True
        assert monitor._task is not None

        await monitor.stop()
        assert monitor._running is False

    @pytest.mark.asyncio
    async def test_collects_metrics(self):
        """Monitor should collect real system metrics."""
        monitor = ResourceMonitor()
        metrics = monitor._collect_metrics()

        assert metrics.memory_total_gb > 0
        assert 0 <= metrics.memory_percent <= 100
        assert metrics.cpu_count > 0

    @pytest.mark.asyncio
    async def test_initial_metrics(self):
        """Before starting, metrics should be default (zeroed)."""
        monitor = ResourceMonitor()
        m = monitor.metrics
        assert m.memory_total_gb == 0.0
