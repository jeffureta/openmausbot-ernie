"""Unit tests for erniectrl.graphing."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from erniectrl.graphing import UsageGraphEngine
from erniectrl.models import (
    ConsumptionInterval,
    FuelType,
    TariffAgreement,
    UsageGraphBucket,
    UsageGraphInsights,
    UsageGraphResult,
    ValidationError,
)


class TestUsageGraphEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = UsageGraphEngine()
        self.intervals = [
            ConsumptionInterval(
                meter_id="MPAN-1",
                fuel_type=FuelType.ELECTRICITY,
                start_at="2026-03-01T00:00:00Z",
                end_at="2026-03-01T00:30:00Z",
                kwh=1.0,
            ),
            ConsumptionInterval(
                meter_id="MPAN-1",
                fuel_type=FuelType.ELECTRICITY,
                start_at="2026-03-01T00:30:00Z",
                end_at="2026-03-01T01:00:00Z",
                kwh=2.0,
            ),
            ConsumptionInterval(
                meter_id="MPRN-1",
                fuel_type=FuelType.GAS,
                start_at="2026-03-01T00:00:00Z",
                end_at="2026-03-01T00:30:00Z",
                kwh=3.0,
            ),
            ConsumptionInterval(
                meter_id="MPAN-1",
                fuel_type=FuelType.ELECTRICITY,
                start_at="2026-03-02T01:00:00Z",
                end_at="2026-03-02T01:30:00Z",
                kwh=10.0,
            ),
        ]
        self.tariffs = [
            TariffAgreement(
                tariff_code="E-1R-VAR",
                display_name="Flexible Octopus",
                fuel_type=FuelType.ELECTRICITY,
                unit_rate_pence=25.0,
                standing_charge_pence=48.0,
            ),
            TariffAgreement(
                tariff_code="G-1R-VAR",
                display_name="Flexible Octopus Gas",
                fuel_type=FuelType.GAS,
                unit_rate_pence=6.0,
                standing_charge_pence=24.0,
            ),
        ]

    def test_resolve_granularity_auto_and_explicit(self) -> None:
        self.assertEqual(self.engine.resolve_granularity("day", "auto"), "half-hour")
        self.assertEqual(self.engine.resolve_granularity("week", "auto"), "day")
        self.assertEqual(self.engine.resolve_granularity("month", "auto"), "day")
        self.assertEqual(self.engine.resolve_granularity("day", "hour"), "hour")
        self.assertEqual(self.engine.resolve_granularity("week", "day"), "day")

    def test_resolve_granularity_invalid_raises(self) -> None:
        with self.assertRaises(ValidationError):
            self.engine.resolve_granularity("year", "auto")
        with self.assertRaises(ValidationError):
            self.engine.resolve_granularity("day", "minute")

    def test_aggregate_buckets_day_granularity_and_cost(self) -> None:
        buckets = self.engine.aggregate_buckets(
            self.intervals, granularity="day", fuel="all", tariffs=self.tariffs
        )
        self.assertEqual(len(buckets), 2)
        self.assertEqual(buckets[0].label, "2026-03-01")
        self.assertAlmostEqual(buckets[0].electricity_kwh, 3.0)
        self.assertAlmostEqual(buckets[0].gas_kwh, 3.0)
        self.assertAlmostEqual(buckets[0].total_kwh, 6.0)
        # Cost day 1: elec (3.0*25 + 48) + gas (3.0*6 + 24) = 123 + 42 = 165p = £1.65
        self.assertAlmostEqual(buckets[0].estimated_cost_gbp or 0.0, 1.65, places=4)

        self.assertEqual(buckets[1].label, "2026-03-02")
        self.assertAlmostEqual(buckets[1].electricity_kwh, 10.0)
        self.assertAlmostEqual(buckets[1].gas_kwh, 0.0)
        # Cost day 2: elec (10.0*25 + 48) = 298p = £2.98
        self.assertAlmostEqual(buckets[1].estimated_cost_gbp or 0.0, 2.98, places=4)

    def test_aggregate_buckets_hour_and_half_hour_proration(self) -> None:
        buckets_hour = self.engine.aggregate_buckets(
            self.intervals[:3], granularity="hour", fuel="elec", tariffs=self.tariffs
        )
        self.assertEqual(len(buckets_hour), 1)
        self.assertAlmostEqual(buckets_hour[0].electricity_kwh, 3.0)
        self.assertAlmostEqual(buckets_hour[0].gas_kwh, 0.0)
        # Elec hour: 3.0*25 + 48/24 = 75 + 2 = 77p = £0.77
        self.assertAlmostEqual(buckets_hour[0].estimated_cost_gbp or 0.0, 0.77, places=4)

        buckets_hh = self.engine.aggregate_buckets(
            self.intervals[:1], granularity="half-hour", fuel="electricity", tariffs=self.tariffs
        )
        self.assertEqual(len(buckets_hh), 1)
        # Elec half-hour: 1.0*25 + 48/48 = 26p = £0.26
        self.assertAlmostEqual(buckets_hh[0].estimated_cost_gbp or 0.0, 0.26, places=4)

    def test_aggregate_buckets_gas_only_and_no_tariffs(self) -> None:
        buckets = self.engine.aggregate_buckets(self.intervals, granularity="day", fuel="gas")
        self.assertEqual(len(buckets), 1)
        self.assertAlmostEqual(buckets[0].gas_kwh, 3.0)
        self.assertIsNone(buckets[0].estimated_cost_gbp)

        with self.assertRaises(ValidationError):
            self.engine.aggregate_buckets(self.intervals, granularity="day", fuel="coal")

    def test_compute_insights_spikes_and_delta(self) -> None:
        buckets = [
            UsageGraphBucket("2026-03-01", "2026-03-01T00:00:00Z", "2026-03-01T23:59:59Z", 2.0, 0.0, 2.0, 0.50),
            UsageGraphBucket("2026-03-02", "2026-03-02T00:00:00Z", "2026-03-02T23:59:59Z", 2.0, 0.0, 2.0, 0.50),
            UsageGraphBucket("2026-03-03", "2026-03-03T00:00:00Z", "2026-03-03T23:59:59Z", 2.0, 0.0, 2.0, 0.50),
            UsageGraphBucket("2026-03-04", "2026-03-04T00:00:00Z", "2026-03-04T23:59:59Z", 10.0, 0.0, 10.0, 2.50),
        ]
        insights = self.engine.compute_insights(buckets, period="week", granularity="day")
        self.assertIsInstance(insights, UsageGraphInsights)
        self.assertAlmostEqual(insights.total_kwh, 16.0)
        self.assertAlmostEqual(insights.average_per_bucket_kwh, 4.0)
        self.assertEqual(insights.peak_label, "2026-03-04")
        self.assertAlmostEqual(insights.peak_kwh, 10.0)
        self.assertEqual(insights.lowest_label, "2026-03-01")
        self.assertEqual(insights.spike_labels, ["2026-03-04"])
        # earlier half = 2+2 = 4, later half = 2+10 = 12 => +200%
        self.assertAlmostEqual(insights.period_delta_pct or 0.0, 200.0)
        self.assertAlmostEqual(insights.estimated_total_cost_gbp or 0.0, 4.0)
        self.assertIn("16.00 kWh", insights.plain_summary)

    def test_render_ascii_svg_html_and_generate(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            result = self.engine.generate(
                account_number="A-DEMO0001",
                intervals=self.intervals,
                period="week",
                granularity="auto",
                fuel="all",
                tariffs=self.tariffs,
                out_dir=Path(tmpdir),
                last_synced_at="2026-03-02T02:00:00Z",
                freshness_status="fresh",
            )
            self.assertIsInstance(result, UsageGraphResult)
            self.assertEqual(result.granularity, "day")
            self.assertIn("█", result.ascii_chart)
            self.assertIn("peak", result.ascii_chart.lower())
            self.assertTrue(Path(result.svg_path).exists())
            self.assertTrue(Path(result.html_path).exists())
            self.assertTrue(result.svg_path.endswith("usage-week-latest.svg"))
            self.assertTrue(result.html_path.endswith("usage-week-latest.html"))

            svg_text = Path(result.svg_path).read_text(encoding="utf-8")
            self.assertIn('<svg xmlns="http://www.w3.org/2000/svg"', svg_text)
            self.assertIn("#38bdf8", svg_text)
            self.assertIn("#f59e0b", svg_text)
            self.assertIn("<title>", svg_text)

            html_text = Path(result.html_path).read_text(encoding="utf-8")
            self.assertIn("<!DOCTYPE html>", html_text)
            self.assertIn("fresh", html_text.lower())
            self.assertIn("A-DEMO0001", html_text)

    def test_render_svg_escapes_title(self) -> None:
        buckets = [
            UsageGraphBucket("2026-03-01", "2026-03-01T00:00:00Z", "2026-03-01T23:59:59Z", 1.0, 0.0, 1.0, None)
        ]
        insights = self.engine.compute_insights(buckets, "day", "day")
        svg = self.engine.render_svg(buckets, insights, title="Usage <script>alert(1)</script>")
        self.assertNotIn("<script>", svg)
        self.assertIn("&lt;script&gt;", svg)


if __name__ == "__main__":
    unittest.main()
