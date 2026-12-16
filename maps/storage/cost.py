"""Railway Object Storage & delivery service cost estimation model (December 2026 rates)."""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

BYTES_PER_GB = 1_000_000_000


@dataclass(frozen=True)
class RailwayPricingRates:
    """Official Railway Storage Buckets & Service pricing rates (December 2026)."""

    storage_usd_per_gb_month: float = 0.015
    s3_ops_usd_per_million: float = 0.0
    bucket_egress_usd_per_gb: float = 0.0
    service_egress_usd_per_gb: float = 0.05
    ram_usd_per_gb_month: float = 10.0
    cpu_usd_per_vcpu_month: float = 20.0
    pro_included_credit_usd: float = 20.0

    def __post_init__(self) -> None:
        for field_name in (
            "storage_usd_per_gb_month",
            "s3_ops_usd_per_million",
            "bucket_egress_usd_per_gb",
            "service_egress_usd_per_gb",
            "ram_usd_per_gb_month",
            "cpu_usd_per_vcpu_month",
            "pro_included_credit_usd",
        ):
            if getattr(self, field_name) < 0:
                raise ValueError(f"Pricing rate {field_name} must be non-negative")


@dataclass(frozen=True)
class CostScenario:
    """Monthly workload profile across storage zones, builder uploads, and HTTP range reads."""

    name: str
    description: str
    published_storage_gb: float
    candidate_storage_gb: float
    restricted_storage_gb: float
    monthly_sessions: int
    mb_per_session_range: float
    mb_per_session_full: float
    builder_upload_gb_month: float
    delivery_ram_gb: float = 0.25
    delivery_avg_vcpu: float = 0.05
    builder_compute_usd_month: float = 0.0
    s3_ops_millions_month: float = 0.1

    def __post_init__(self) -> None:
        for field_name in (
            "published_storage_gb",
            "candidate_storage_gb",
            "restricted_storage_gb",
            "monthly_sessions",
            "mb_per_session_range",
            "mb_per_session_full",
            "builder_upload_gb_month",
            "delivery_ram_gb",
            "delivery_avg_vcpu",
            "builder_compute_usd_month",
            "s3_ops_millions_month",
        ):
            if getattr(self, field_name) < 0:
                raise ValueError(f"Scenario parameter {field_name} must be non-negative")


@dataclass(frozen=True)
class CostBreakdown:
    """Itemized monthly cost breakdown comparing byte-range vs full-archive delivery."""

    scenario_name: str
    total_storage_gb: float
    billed_storage_gb_month: int
    exact_storage_usd_month: float
    billed_storage_usd_month: float
    s3_ops_usd_month: float
    bucket_egress_usd_month: float
    builder_upload_egress_gb_month: float
    builder_upload_egress_usd_month: float
    delivery_egress_gb_month: float
    delivery_egress_usd_month: float
    full_download_egress_gb_month: float
    full_download_egress_usd_month: float
    range_egress_savings_usd_month: float
    range_egress_savings_pct: float
    delivery_compute_usd_month: float
    builder_compute_usd_month: float
    total_monthly_usd: float
    total_monthly_usd_without_ranges: float
    net_above_pro_credit_usd: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_name": self.scenario_name,
            "total_storage_gb": round(self.total_storage_gb, 6),
            "billed_storage_gb_month": self.billed_storage_gb_month,
            "exact_storage_usd_month": round(self.exact_storage_usd_month, 6),
            "billed_storage_usd_month": round(self.billed_storage_usd_month, 6),
            "s3_ops_usd_month": round(self.s3_ops_usd_month, 6),
            "bucket_egress_usd_month": round(self.bucket_egress_usd_month, 6),
            "builder_upload_egress_gb_month": round(self.builder_upload_egress_gb_month, 6),
            "builder_upload_egress_usd_month": round(self.builder_upload_egress_usd_month, 6),
            "delivery_egress_gb_month": round(self.delivery_egress_gb_month, 6),
            "delivery_egress_usd_month": round(self.delivery_egress_usd_month, 6),
            "full_download_egress_gb_month": round(self.full_download_egress_gb_month, 6),
            "full_download_egress_usd_month": round(self.full_download_egress_usd_month, 6),
            "range_egress_savings_usd_month": round(self.range_egress_savings_usd_month, 6),
            "range_egress_savings_pct": round(self.range_egress_savings_pct, 4),
            "delivery_compute_usd_month": round(self.delivery_compute_usd_month, 6),
            "builder_compute_usd_month": round(self.builder_compute_usd_month, 6),
            "total_monthly_usd": round(self.total_monthly_usd, 6),
            "total_monthly_usd_without_ranges": round(
                self.total_monthly_usd_without_ranges, 6
            ),
            "net_above_pro_credit_usd": round(self.net_above_pro_credit_usd, 6),
        }


def estimate_monthly_cost(
    scenario: CostScenario,
    rates: RailwayPricingRates = RailwayPricingRates(),
) -> CostBreakdown:
    """Estimate monthly Railway storage, transfer, and delivery compute costs for a scenario."""
    total_storage_gb = (
        scenario.published_storage_gb
        + scenario.candidate_storage_gb
        + scenario.restricted_storage_gb
    )
    billed_storage_gb = math.ceil(total_storage_gb) if total_storage_gb > 0 else 0
    exact_storage_usd = total_storage_gb * rates.storage_usd_per_gb_month
    billed_storage_usd = billed_storage_gb * rates.storage_usd_per_gb_month

    s3_ops_usd = scenario.s3_ops_millions_month * rates.s3_ops_usd_per_million

    delivery_egress_gb = (scenario.monthly_sessions * scenario.mb_per_session_range) / 1000.0
    full_download_egress_gb = (scenario.monthly_sessions * scenario.mb_per_session_full) / 1000.0

    bucket_egress_usd = delivery_egress_gb * rates.bucket_egress_usd_per_gb
    full_bucket_egress_usd = full_download_egress_gb * rates.bucket_egress_usd_per_gb

    builder_upload_egress_usd = (
        scenario.builder_upload_gb_month * rates.service_egress_usd_per_gb
    )
    delivery_egress_usd = delivery_egress_gb * rates.service_egress_usd_per_gb
    full_download_egress_usd = full_download_egress_gb * rates.service_egress_usd_per_gb

    range_savings_usd = max(0.0, full_download_egress_usd - delivery_egress_usd)
    range_savings_pct = (
        ((full_download_egress_gb - delivery_egress_gb) / full_download_egress_gb) * 100.0
        if full_download_egress_gb > 0
        else 0.0
    )

    delivery_compute_usd = (
        scenario.delivery_ram_gb * rates.ram_usd_per_gb_month
        + scenario.delivery_avg_vcpu * rates.cpu_usd_per_vcpu_month
    )

    total_monthly_usd = (
        billed_storage_usd
        + s3_ops_usd
        + bucket_egress_usd
        + builder_upload_egress_usd
        + delivery_egress_usd
        + delivery_compute_usd
        + scenario.builder_compute_usd_month
    )
    total_without_ranges = (
        billed_storage_usd
        + s3_ops_usd
        + full_bucket_egress_usd
        + builder_upload_egress_usd
        + full_download_egress_usd
        + delivery_compute_usd
        + scenario.builder_compute_usd_month
    )
    net_above_credit = max(0.0, total_monthly_usd - rates.pro_included_credit_usd)

    return CostBreakdown(
        scenario_name=scenario.name,
        total_storage_gb=total_storage_gb,
        billed_storage_gb_month=billed_storage_gb,
        exact_storage_usd_month=exact_storage_usd,
        billed_storage_usd_month=billed_storage_usd,
        s3_ops_usd_month=s3_ops_usd,
        bucket_egress_usd_month=bucket_egress_usd,
        builder_upload_egress_gb_month=scenario.builder_upload_gb_month,
        builder_upload_egress_usd_month=builder_upload_egress_usd,
        delivery_egress_gb_month=delivery_egress_gb,
        delivery_egress_usd_month=delivery_egress_usd,
        full_download_egress_gb_month=full_download_egress_gb,
        full_download_egress_usd_month=full_download_egress_usd,
        range_egress_savings_usd_month=range_savings_usd,
        range_egress_savings_pct=range_savings_pct,
        delivery_compute_usd_month=delivery_compute_usd,
        builder_compute_usd_month=scenario.builder_compute_usd_month,
        total_monthly_usd=total_monthly_usd,
        total_monthly_usd_without_ranges=total_without_ranges,
        net_above_pro_credit_usd=net_above_credit,
    )


def fixture_cost_report(
    storage_bytes_by_zone: Mapping[str, int],
    uploaded_bytes: int,
    served_bytes: int,
    *,
    rates: RailwayPricingRates = RailwayPricingRates(),
) -> dict[str, Any]:
    """Compute exact fractional and Railway whole-GB billed costs from measured fixture bytes."""
    if uploaded_bytes < 0 or served_bytes < 0:
        raise ValueError("uploaded_bytes and served_bytes must be non-negative")
    zones_clean: dict[str, int] = {}
    for zone_name, byte_count in storage_bytes_by_zone.items():
        if byte_count < 0:
            raise ValueError(f"Negative storage byte count for zone {zone_name!r}")
        zones_clean[str(zone_name)] = int(byte_count)

    total_storage_bytes = sum(zones_clean.values())
    total_storage_gb = total_storage_bytes / BYTES_PER_GB
    billed_storage_gb = math.ceil(total_storage_gb) if total_storage_bytes > 0 else 0
    exact_storage_usd = total_storage_gb * rates.storage_usd_per_gb_month
    billed_storage_usd = billed_storage_gb * rates.storage_usd_per_gb_month

    uploaded_gb = uploaded_bytes / BYTES_PER_GB
    served_gb = served_bytes / BYTES_PER_GB
    upload_egress_usd = uploaded_gb * rates.service_egress_usd_per_gb
    bucket_egress_usd = served_gb * rates.bucket_egress_usd_per_gb
    delivery_egress_usd = served_gb * rates.service_egress_usd_per_gb

    return {
        "pricing_basis": {
            "bytes_per_gb": BYTES_PER_GB,
            "storage_usd_per_gb_month": rates.storage_usd_per_gb_month,
            "s3_ops_usd_per_million": rates.s3_ops_usd_per_million,
            "bucket_egress_usd_per_gb": rates.bucket_egress_usd_per_gb,
            "service_egress_usd_per_gb": rates.service_egress_usd_per_gb,
        },
        "storage_bytes_by_zone": zones_clean,
        "total_storage_bytes": total_storage_bytes,
        "total_storage_gb": round(total_storage_gb, 9),
        "billed_storage_gb_month": billed_storage_gb,
        "exact_storage_usd_month": round(exact_storage_usd, 9),
        "billed_storage_usd_month": round(billed_storage_usd, 6),
        "uploaded_bytes": int(uploaded_bytes),
        "uploaded_gb": round(uploaded_gb, 9),
        "builder_upload_egress_usd": round(upload_egress_usd, 9),
        "served_bytes": int(served_bytes),
        "served_gb": round(served_gb, 9),
        "bucket_egress_usd": round(bucket_egress_usd, 9),
        "delivery_service_egress_usd": round(delivery_egress_usd, 9),
        "total_exact_usd": round(
            exact_storage_usd + upload_egress_usd + bucket_egress_usd + delivery_egress_usd,
            9,
        ),
        "total_billed_storage_plus_transfer_usd": round(
            billed_storage_usd + upload_egress_usd + bucket_egress_usd + delivery_egress_usd,
            6,
        ),
    }


DEFAULT_SCENARIOS: Mapping[str, CostScenario] = MappingProxyType(
    {
        "v5_1_nautical_baseline": CostScenario(
            name="v5_1_nautical_baseline",
            description="V5.1 4-archive nautical chart release (4 retained editions, 10k sessions/mo)",
            published_storage_gb=1.34,
            candidate_storage_gb=0.50,
            restricted_storage_gb=0.25,
            monthly_sessions=10_000,
            mb_per_session_range=2.5,
            mb_per_session_full=334.0,
            builder_upload_gb_month=0.67,
            delivery_ram_gb=0.25,
            delivery_avg_vcpu=0.05,
            builder_compute_usd_month=0.0,
        ),
        "v5_4_low": CostScenario(
            name="v5_4_low",
            description="V5.4 full coastal forecast — quiet season (5k sessions/mo)",
            published_storage_gb=2.00,
            candidate_storage_gb=0.60,
            restricted_storage_gb=0.40,
            monthly_sessions=5_000,
            mb_per_session_range=3.0,
            mb_per_session_full=450.0,
            builder_upload_gb_month=1.50,
            delivery_ram_gb=0.25,
            delivery_avg_vcpu=0.05,
            builder_compute_usd_month=0.01,
        ),
        "v5_4_moderate": CostScenario(
            name="v5_4_moderate",
            description="V5.4 full coastal forecast — typical boating season (25k sessions/mo)",
            published_storage_gb=2.30,
            candidate_storage_gb=0.70,
            restricted_storage_gb=0.50,
            monthly_sessions=25_000,
            mb_per_session_range=3.0,
            mb_per_session_full=450.0,
            builder_upload_gb_month=3.00,
            delivery_ram_gb=0.25,
            delivery_avg_vcpu=0.05,
            builder_compute_usd_month=0.22,
        ),
        "v5_4_storm_peak": CostScenario(
            name="v5_4_storm_peak",
            description="V5.4 full coastal forecast — nor'easter surge event (100k sessions/mo)",
            published_storage_gb=2.60,
            candidate_storage_gb=0.90,
            restricted_storage_gb=0.50,
            monthly_sessions=100_000,
            mb_per_session_range=3.0,
            mb_per_session_full=450.0,
            builder_upload_gb_month=6.00,
            delivery_ram_gb=0.35,
            delivery_avg_vcpu=0.08,
            builder_compute_usd_month=0.25,
        ),
    }
)


def format_markdown_summary(
    rates: RailwayPricingRates = RailwayPricingRates(),
) -> str:
    """Format a Markdown table summarizing all default Railway cost scenarios."""
    lines = [
        "# Railway Map Storage & Delivery Monthly Cost Model (Dec 2026 Rates)",
        "",
        "| Scenario | Stored (GB) | Billed (GB-mo) | Storage ($) | Upload Egress ($) | Delivery Egress ($) | Compute ($) | Total ($/mo) | Range Savings (%) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for scenario in DEFAULT_SCENARIOS.values():
        b = estimate_monthly_cost(scenario, rates=rates)
        compute = b.delivery_compute_usd_month + b.builder_compute_usd_month
        lines.append(
            f"| `{b.scenario_name}` | {b.total_storage_gb:.2f} | {b.billed_storage_gb_month} | "
            f"${b.billed_storage_usd_month:.3f} | ${b.builder_upload_egress_usd_month:.3f} | "
            f"${b.delivery_egress_usd_month:.3f} | ${compute:.2f} | "
            f"**${b.total_monthly_usd:.2f}** | {b.range_egress_savings_pct:.2f}% |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Estimate Railway Object Storage & delivery service monthly costs."
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    args = parser.parse_args(argv)
    rates = RailwayPricingRates()
    if args.format == "json":
        payload = {
            "rates": {
                "storage_usd_per_gb_month": rates.storage_usd_per_gb_month,
                "s3_ops_usd_per_million": rates.s3_ops_usd_per_million,
                "bucket_egress_usd_per_gb": rates.bucket_egress_usd_per_gb,
                "service_egress_usd_per_gb": rates.service_egress_usd_per_gb,
                "ram_usd_per_gb_month": rates.ram_usd_per_gb_month,
                "cpu_usd_per_vcpu_month": rates.cpu_usd_per_vcpu_month,
                "pro_included_credit_usd": rates.pro_included_credit_usd,
            },
            "scenarios": {
                name: estimate_monthly_cost(scenario, rates=rates).to_dict()
                for name, scenario in DEFAULT_SCENARIOS.items()
            },
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(format_markdown_summary(rates=rates))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
