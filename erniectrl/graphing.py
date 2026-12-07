"""Usage graphing, aggregation, insights, and ASCII/SVG/HTML rendering."""

from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from erniectrl.models import (
    ConsumptionInterval,
    FuelType,
    TariffAgreement,
    UsageGraphBucket,
    UsageGraphInsights,
    UsageGraphResult,
    ValidationError,
)

_VALID_PERIODS = {"day", "week", "month"}
_VALID_GRANULARITIES = {"auto", "half-hour", "hour", "day"}
_VALID_FUELS = {"all", "elec", "electricity", "gas"}
_STANDING_DIVISOR = {"day": 1.0, "hour": 24.0, "half-hour": 48.0}


def _parse_iso(ts: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _bucket_key_and_bounds(dt: datetime, granularity: str) -> tuple[str, str, str, str]:
    """Return (sort_key, label, start_at_iso, end_at_iso) for a timestamp."""
    if granularity == "day":
        start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        label = start.strftime("%Y-%m-%d")
    elif granularity == "hour":
        start = dt.replace(minute=0, second=0, microsecond=0)
        end = start + timedelta(hours=1)
        label = start.strftime("%Y-%m-%d %H:00")
    else:  # half-hour
        minute = 0 if dt.minute < 30 else 30
        start = dt.replace(minute=minute, second=0, microsecond=0)
        end = start + timedelta(minutes=30)
        label = start.strftime("%Y-%m-%d %H:%M")
    return (
        start.isoformat(),
        label,
        start.isoformat().replace("+00:00", "Z"),
        end.isoformat().replace("+00:00", "Z"),
    )


class UsageGraphEngine:
    """Aggregates energy consumption intervals and renders ASCII, SVG, and HTML."""

    def resolve_granularity(self, period: str, granularity: str = "auto") -> str:
        """Validate period and granularity, resolving 'auto' to a concrete bucket size."""
        p = period.strip().lower()
        g = granularity.strip().lower()
        if p not in _VALID_PERIODS:
            raise ValidationError(f"Invalid period '{period}'. Expected one of: day, week, month.")
        if g not in _VALID_GRANULARITIES:
            raise ValidationError(
                f"Invalid granularity '{granularity}'. Expected one of: auto, half-hour, hour, day."
            )
        if g == "auto":
            return "half-hour" if p == "day" else "day"
        return g

    def aggregate_buckets(
        self,
        intervals: list[ConsumptionInterval],
        granularity: str,
        fuel: str = "all",
        tariffs: Optional[list[TariffAgreement]] = None,
    ) -> list[UsageGraphBucket]:
        """Filter intervals by fuel, group chronologically, and estimate GBP cost."""
        g = granularity.strip().lower()
        if g not in _STANDING_DIVISOR:
            raise ValidationError(f"Invalid granularity '{granularity}'.")

        f = fuel.strip().lower()
        if f not in _VALID_FUELS:
            raise ValidationError(f"Invalid fuel '{fuel}'. Expected one of: all, elec, electricity, gas.")

        allowed_fuels: set[FuelType]
        if f in {"elec", "electricity"}:
            allowed_fuels = {FuelType.ELECTRICITY}
        elif f == "gas":
            allowed_fuels = {FuelType.GAS}
        else:
            allowed_fuels = {FuelType.ELECTRICITY, FuelType.GAS}

        tariff_by_fuel: dict[FuelType, TariffAgreement] = {}
        for t in tariffs or []:
            if t.unit_rate_pence > 0 and t.fuel_type not in tariff_by_fuel:
                tariff_by_fuel[t.fuel_type] = t

        grouped: dict[str, dict[str, object]] = {}
        for iv in intervals:
            if iv.fuel_type not in allowed_fuels:
                continue
            dt = _parse_iso(iv.start_at)
            sort_key, label, start_iso, end_iso = _bucket_key_and_bounds(dt, g)
            entry = grouped.setdefault(
                sort_key,
                {
                    "label": label,
                    "start_at": start_iso,
                    "end_at": end_iso,
                    "elec": 0.0,
                    "gas": 0.0,
                },
            )
            if iv.fuel_type == FuelType.ELECTRICITY:
                entry["elec"] = float(entry["elec"]) + float(iv.kwh)
            else:
                entry["gas"] = float(entry["gas"]) + float(iv.kwh)

        divisor = _STANDING_DIVISOR[g]
        buckets: list[UsageGraphBucket] = []
        for sort_key in sorted(grouped):
            entry = grouped[sort_key]
            elec_kwh = round(float(entry["elec"]), 4)
            gas_kwh = round(float(entry["gas"]), 4)
            total_kwh = round(elec_kwh + gas_kwh, 4)

            cost_gbp: Optional[float] = None
            total_pence = 0.0
            has_cost = False
            if elec_kwh > 0 and FuelType.ELECTRICITY in tariff_by_fuel:
                t = tariff_by_fuel[FuelType.ELECTRICITY]
                total_pence += elec_kwh * t.unit_rate_pence + (t.standing_charge_pence / divisor)
                has_cost = True
            if gas_kwh > 0 and FuelType.GAS in tariff_by_fuel:
                t = tariff_by_fuel[FuelType.GAS]
                total_pence += gas_kwh * t.unit_rate_pence + (t.standing_charge_pence / divisor)
                has_cost = True
            if has_cost:
                cost_gbp = round(total_pence / 100.0, 4)

            buckets.append(
                UsageGraphBucket(
                    label=str(entry["label"]),
                    start_at=str(entry["start_at"]),
                    end_at=str(entry["end_at"]),
                    electricity_kwh=elec_kwh,
                    gas_kwh=gas_kwh,
                    total_kwh=total_kwh,
                    estimated_cost_gbp=cost_gbp,
                )
            )
        return buckets

    def compute_insights(
        self,
        buckets: list[UsageGraphBucket],
        period: str,
        granularity: str,
    ) -> UsageGraphInsights:
        """Compute summary statistics, spikes, half-period delta, and plain summary."""
        if not buckets:
            return UsageGraphInsights(
                total_kwh=0.0,
                electricity_kwh=0.0,
                gas_kwh=0.0,
                average_per_bucket_kwh=0.0,
                peak_label="n/a",
                peak_kwh=0.0,
                lowest_label="n/a",
                lowest_kwh=0.0,
                estimated_total_cost_gbp=None,
                period_delta_pct=None,
                spike_labels=[],
                plain_summary=f"No usage data recorded for this {period}.",
            )

        total_kwh = round(sum(b.total_kwh for b in buckets), 4)
        elec_kwh = round(sum(b.electricity_kwh for b in buckets), 4)
        gas_kwh = round(sum(b.gas_kwh for b in buckets), 4)
        avg_kwh = round(total_kwh / len(buckets), 4)

        peak_bucket = max(buckets, key=lambda b: b.total_kwh)
        low_bucket = min(buckets, key=lambda b: b.total_kwh)

        costs = [b.estimated_cost_gbp for b in buckets if b.estimated_cost_gbp is not None]
        est_cost = round(sum(costs), 2) if costs else None

        spike_labels = (
            [b.label for b in buckets if b.total_kwh > 1.5 * avg_kwh]
            if len(buckets) >= 3 and avg_kwh > 0
            else []
        )

        period_delta_pct: Optional[float] = None
        if len(buckets) >= 2:
            mid = len(buckets) // 2
            earlier = sum(b.total_kwh for b in buckets[:mid])
            later = sum(b.total_kwh for b in buckets[mid:])
            if earlier > 0:
                period_delta_pct = round(((later - earlier) / earlier) * 100.0, 2)

        cost_part = f" (est. £{est_cost:.2f})" if est_cost is not None else ""
        delta_part = ""
        if period_delta_pct is not None:
            direction = "up" if period_delta_pct >= 0 else "down"
            delta_part = f" Usage trended {direction} {abs(period_delta_pct):.1f}% in the second half."
        spike_part = f" Spikes detected at: {', '.join(spike_labels)}." if spike_labels else ""

        plain_summary = (
            f"Total usage over this {period} ({granularity} buckets): {total_kwh:.2f} kWh{cost_part}, "
            f"averaging {avg_kwh:.2f} kWh per bucket. Peak was {peak_bucket.label} "
            f"({peak_bucket.total_kwh:.2f} kWh).{delta_part}{spike_part}"
        )

        return UsageGraphInsights(
            total_kwh=total_kwh,
            electricity_kwh=elec_kwh,
            gas_kwh=gas_kwh,
            average_per_bucket_kwh=avg_kwh,
            peak_label=peak_bucket.label,
            peak_kwh=peak_bucket.total_kwh,
            lowest_label=low_bucket.label,
            lowest_kwh=low_bucket.total_kwh,
            estimated_total_cost_gbp=est_cost,
            period_delta_pct=period_delta_pct,
            spike_labels=spike_labels,
            plain_summary=plain_summary,
        )

    def render_ascii_chart(
        self,
        buckets: list[UsageGraphBucket],
        insights: UsageGraphInsights,
        bar_width: int = 24,
    ) -> str:
        """Render a compact Unicode block bar chart for terminal output."""
        if not buckets:
            return "No usage data available."
        max_kwh = max((b.total_kwh for b in buckets), default=0.0)
        lines: list[str] = []
        for b in buckets:
            filled = int(round((b.total_kwh / max_kwh) * bar_width)) if max_kwh > 0 else 0
            filled = max(filled, 1) if b.total_kwh > 0 else 0
            bar = "█" * filled
            cost_str = f" (£{b.estimated_cost_gbp:.2f})" if b.estimated_cost_gbp is not None else ""
            peak_marker = " *PEAK*" if b.label == insights.peak_label else ""
            lines.append(f"{b.label:<16} | {bar:<{bar_width}} {b.total_kwh:6.2f} kWh{cost_str}{peak_marker}")
        return "\n".join(lines)

    def render_svg(
        self,
        buckets: list[UsageGraphBucket],
        insights: UsageGraphInsights,
        title: str,
    ) -> str:
        """Render a standalone stacked bar SVG chart."""
        width = 820
        height = 360
        pad_left = 60
        pad_right = 30
        pad_top = 50
        pad_bottom = 60
        plot_w = width - pad_left - pad_right
        plot_h = height - pad_top - pad_bottom

        safe_title = html.escape(title)
        max_kwh = max((b.total_kwh for b in buckets), default=1.0) or 1.0

        parts: list[str] = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}">',
            '<rect width="100%" height="100%" fill="#0f172a" rx="8"/>',
            f'<text x="{pad_left}" y="28" fill="#f8fafc" font-size="16" font-family="system-ui, sans-serif" font-weight="600">{safe_title}</text>',
            # Legend
            '<rect x="600" y="16" width="12" height="12" fill="#38bdf8" rx="2"/>',
            '<text x="618" y="26" fill="#cbd5e1" font-size="12" font-family="system-ui, sans-serif">Electricity</text>',
            '<rect x="700" y="16" width="12" height="12" fill="#f59e0b" rx="2"/>',
            '<text x="718" y="26" fill="#cbd5e1" font-size="12" font-family="system-ui, sans-serif">Gas</text>',
        ]

        # Gridlines (4 steps)
        for i in range(5):
            y = pad_top + plot_h - (i / 4) * plot_h
            val = (i / 4) * max_kwh
            parts.append(
                f'<line x1="{pad_left}" y1="{y:.1f}" x2="{width - pad_right}" y2="{y:.1f}" stroke="#334155" stroke-dasharray="3,3"/>'
            )
            parts.append(
                f'<text x="{pad_left - 8}" y="{y + 4:.1f}" text-anchor="end" fill="#94a3b8" font-size="11" font-family="system-ui, sans-serif">{val:.1f}</text>'
            )

        if buckets:
            step = plot_w / len(buckets)
            bar_w = max(4.0, min(40.0, step * 0.65))
            for idx, b in enumerate(buckets):
                cx = pad_left + idx * step + (step - bar_w) / 2
                elec_h = (b.electricity_kwh / max_kwh) * plot_h
                gas_h = (b.gas_kwh / max_kwh) * plot_h
                elec_y = pad_top + plot_h - elec_h
                gas_y = elec_y - gas_h
                is_peak = b.label == insights.peak_label
                stroke_attr = ' stroke="#f43f5e" stroke-width="2"' if is_peak else ""
                tooltip = html.escape(
                    f"{b.label}: {b.total_kwh:.2f} kWh (Elec {b.electricity_kwh:.2f}, Gas {b.gas_kwh:.2f})"
                )

                parts.append(f"<g{stroke_attr}>")
                parts.append(f"<title>{tooltip}</title>")
                if b.electricity_kwh > 0:
                    parts.append(
                        f'<rect x="{cx:.1f}" y="{elec_y:.1f}" width="{bar_w:.1f}" height="{elec_h:.1f}" fill="#38bdf8"/>'
                    )
                if b.gas_kwh > 0:
                    parts.append(
                        f'<rect x="{cx:.1f}" y="{gas_y:.1f}" width="{bar_w:.1f}" height="{gas_h:.1f}" fill="#f59e0b"/>'
                    )
                parts.append("</g>")

                if len(buckets) <= 14 or idx % max(1, len(buckets) // 10) == 0:
                    safe_lbl = html.escape(b.label[-5:] if len(b.label) > 10 else b.label)
                    parts.append(
                        f'<text x="{cx + bar_w / 2:.1f}" y="{height - pad_bottom + 18}" text-anchor="middle" fill="#94a3b8" font-size="10" font-family="system-ui, sans-serif">{safe_lbl}</text>'
                    )

        parts.append("</svg>")
        return "\n".join(parts)

    def render_html(
        self,
        buckets: list[UsageGraphBucket],
        insights: UsageGraphInsights,
        svg_markup: str,
        title: str,
        last_synced_at: Optional[str],
        freshness_status: str,
    ) -> str:
        """Render a self-contained dark-mode-friendly HTML5 usage report."""
        safe_title = html.escape(title)
        safe_freshness = html.escape(freshness_status)
        safe_synced = html.escape(last_synced_at or "Never")
        safe_summary = html.escape(insights.plain_summary)
        cost_display = f"£{insights.estimated_total_cost_gbp:.2f}" if insights.estimated_total_cost_gbp is not None else "N/A"

        rows = []
        for b in buckets:
            cost_cell = f"£{b.estimated_cost_gbp:.2f}" if b.estimated_cost_gbp is not None else "N/A"
            rows.append(
                f"<tr><td>{html.escape(b.label)}</td>"
                f"<td>{b.electricity_kwh:.2f}</td>"
                f"<td>{b.gas_kwh:.2f}</td>"
                f"<td>{b.total_kwh:.2f}</td>"
                f"<td>{cost_cell}</td></tr>"
            )
        table_rows = "\n".join(rows) if rows else '<tr><td colspan="5">No data</td></tr>'

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>{safe_title}</title>
  <style>
    body {{ background:#020617; color:#e2e8f0; font-family:system-ui,sans-serif; margin:0; padding:24px; }}
    .wrap {{ max-width:900px; margin:0 auto; }}
    .badge {{ display:inline-block; padding:4px 10px; border-radius:999px; background:#1e293b; color:#38bdf8; font-size:12px; }}
    .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin:16px 0; }}
    .card {{ background:#0f172a; border:1px solid #1e293b; border-radius:8px; padding:12px; }}
    .card .val {{ font-size:20px; font-weight:700; color:#f8fafc; }}
    .card .lbl {{ font-size:12px; color:#94a3b8; }}
    table {{ width:100%; border-collapse:collapse; margin-top:20px; background:#0f172a; border-radius:8px; overflow:hidden; }}
    th, td {{ padding:10px 12px; text-align:left; border-bottom:1px solid #1e293b; font-size:13px; }}
    th {{ color:#94a3b8; }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>{safe_title}</h1>
    <span class="badge">Freshness: {safe_freshness} | Synced: {safe_synced}</span>
    <p>{safe_summary}</p>
    <div class="kpis">
      <div class="card"><div class="lbl">Total Usage</div><div class="val">{insights.total_kwh:.2f} kWh</div></div>
      <div class="card"><div class="lbl">Avg / Bucket</div><div class="val">{insights.average_per_bucket_kwh:.2f} kWh</div></div>
      <div class="card"><div class="lbl">Peak ({html.escape(insights.peak_label)})</div><div class="val">{insights.peak_kwh:.2f} kWh</div></div>
      <div class="card"><div class="lbl">Est. Cost</div><div class="val">{cost_display}</div></div>
    </div>
    {svg_markup}
    <table>
      <thead><tr><th>Bucket</th><th>Electricity (kWh)</th><th>Gas (kWh)</th><th>Total (kWh)</th><th>Est. Cost</th></tr></thead>
      <tbody>{table_rows}</tbody>
    </table>
  </div>
</body>
</html>
"""

    def generate(
        self,
        account_number: str,
        intervals: list[ConsumptionInterval],
        period: str,
        granularity: str = "auto",
        fuel: str = "all",
        tariffs: Optional[list[TariffAgreement]] = None,
        out_dir: Path | str = ".",
        last_synced_at: Optional[str] = None,
        freshness_status: str = "unknown",
        cached_offline: bool = False,
        sync_warning: Optional[str] = None,
    ) -> UsageGraphResult:
        """Run the full aggregation, insight, and rendering pipeline and write SVG/HTML files."""
        resolved_granularity = self.resolve_granularity(period, granularity)
        buckets = self.aggregate_buckets(intervals, resolved_granularity, fuel=fuel, tariffs=tariffs)
        insights = self.compute_insights(buckets, period=period, granularity=resolved_granularity)
        ascii_chart = self.render_ascii_chart(buckets, insights)

        title = f"Energy Usage ({period.capitalize()} / {resolved_granularity}) - {account_number}"
        svg_markup = self.render_svg(buckets, insights, title=title)
        html_markup = self.render_html(
            buckets,
            insights,
            svg_markup=svg_markup,
            title=title,
            last_synced_at=last_synced_at,
            freshness_status=freshness_status,
        )

        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        svg_file = out_path / f"usage-{period}-latest.svg"
        html_file = out_path / f"usage-{period}-latest.html"
        svg_file.write_text(svg_markup, encoding="utf-8")
        html_file.write_text(html_markup, encoding="utf-8")

        return UsageGraphResult(
            account_number=account_number,
            period=period,
            granularity=resolved_granularity,
            fuel=fuel,
            buckets=buckets,
            insights=insights,
            ascii_chart=ascii_chart,
            svg_path=str(svg_file),
            html_path=str(html_file),
            last_synced_at=last_synced_at,
            freshness_status=freshness_status,
            cached_offline=cached_offline,
            sync_warning=sync_warning,
        )
