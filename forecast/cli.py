"""CLI for V3 operational forecast monitoring, scheduled refreshes, and rollbacks."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .monitor import DEFAULT_FORECASTS_ROOT, DEFAULT_HEALTH_OUTPUT, DEFAULT_POLICY_PATH, _parse_any_ts, run_operational_monitor
from .publisher import publish_run, rollback_run


def _cmd_monitor(args: argparse.Namespace) -> int:
    now_dt = _parse_any_ts(args.now) if args.now else None
    if args.now and now_dt is None:
        print(f"Invalid --now timestamp: {args.now}", file=sys.stderr)
        return 2
    fixture_map = json.loads(args.fixture.read_text(encoding="utf-8")) if args.fixture else None
    report = run_operational_monitor(
        policy_path=args.policy,
        forecasts_root=args.forecasts_root,
        output_path=args.output,
        feed_filter=args.feed or None,
        simulate_outage=args.simulate_outage or None,
        fixture_map=fixture_map,
        check_upstream=not args.local_only,
        now_dt=now_dt,
        timeout=args.timeout,
    )
    s = report["summary"]
    print(
        f"Operational monitor ({report['generated_at']}): "
        f"total={s['total_feeds']} fresh={s['fresh']} stale={s['stale']} "
        f"provider_failure={s['provider_failure']} missing_data={s['missing_data']} "
        f"overdue={s['overdue']} warnings={s['warnings']}"
    )
    return 0


def _cmd_refresh(args: argparse.Namespace) -> int:
    from .providers import dwd_gwam, dwd_icon, ecmwf_ifs, ecmwf_wam, noaa_gfs, noaa_gfswave, noaa_hrrr, pressure_models

    steps = list(range(0, 49, 3))
    target = args.model
    root = args.forecasts_root

    wind_map = {
        "gfs": noaa_gfs.fetch_wind_run,
        "hrrr": noaa_hrrr.fetch_wind_run,
        "ecmwf-ifs": ecmwf_ifs.fetch_wind_run,
        "dwd-icon": dwd_icon.fetch_wind_run,
    }
    pressure_map = {
        "gfs": pressure_models.fetch_gfs_pressure_run,
        "hrrr": pressure_models.fetch_hrrr_pressure_run,
        "ecmwf-ifs": pressure_models.fetch_ecmwf_ifs_pressure_run,
        "dwd-icon": pressure_models.fetch_dwd_icon_pressure_run,
    }
    wave_map = {
        "gfswave": noaa_gfswave.fetch_wave_run,
        "ecmwf-wam": ecmwf_wam.fetch_wave_run,
        "dwd-gwam": dwd_gwam.fetch_wave_run,
    }

    if target in ("all", *wind_map.keys()):
        keys = list(wind_map.keys()) if target == "all" else [target]
        for k in keys:
            manifest, subsets, _ = wind_map[k](steps_hours=steps)
            pub = publish_run(root, manifest, subsets)
            print(f"Published {pub['dataset']} run={pub['run_id']}")
            # Keep matching MSLP model strictly aligned to the wind cycle
            pm, ps, _ = pressure_map[k](run_dt=_parse_any_ts(pub["run_time"]), steps_hours=steps, forecasts_root=root)
            ppub = publish_run(root, pm, ps)
            print(f"Published {ppub['dataset']} run={ppub['run_id']}")

    if target in ("all", *wave_map.keys()):
        keys = list(wave_map.keys()) if target == "all" else [target]
        for k in keys:
            wm, ws, _ = wave_map[k](steps_hours=steps)
            wpub = publish_run(root, wm, ws)
            print(f"Published {wpub['dataset']} run={wpub['run_id']}")
    return 0


def _cmd_rollback(args: argparse.Namespace) -> int:
    ptr = rollback_run(args.forecasts_root, args.dataset, target_run_id=args.run_id or None)
    print(f"Rolled back {ptr['dataset']} to run={ptr['current_run']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Town of Provincetown V3 Forecast CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_mon = sub.add_parser("monitor", help="Check freshness and health of all 15 operational feeds.")
    p_mon.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH)
    p_mon.add_argument("--forecasts-root", type=Path, default=DEFAULT_FORECASTS_ROOT)
    p_mon.add_argument("--output", type=Path, default=DEFAULT_HEALTH_OUTPUT)
    p_mon.add_argument("--feed", type=str, default="")
    p_mon.add_argument("--simulate-outage", type=str, default="")
    p_mon.add_argument("--fixture", type=Path, default=None)
    p_mon.add_argument("--now", type=str, default="")
    p_mon.add_argument("--local-only", action="store_true")
    p_mon.add_argument("--timeout", type=int, default=15)
    p_mon.set_defaults(func=_cmd_monitor)

    p_ref = sub.add_parser("refresh", help="Refresh operational forecast datasets from upstream providers.")
    p_ref.add_argument("--model", default="all", choices=["all", "gfs", "hrrr", "ecmwf-ifs", "dwd-icon", "gfswave", "ecmwf-wam", "dwd-gwam"])
    p_ref.add_argument("--forecasts-root", type=Path, default=DEFAULT_FORECASTS_ROOT)
    p_ref.set_defaults(func=_cmd_refresh)

    p_rb = sub.add_parser("rollback", help="Roll back a forecast dataset pointer to a previous verified run.")
    p_rb.add_argument("--dataset", required=True)
    p_rb.add_argument("--run-id", default="")
    p_rb.add_argument("--forecasts-root", type=Path, default=DEFAULT_FORECASTS_ROOT)
    p_rb.set_defaults(func=_cmd_rollback)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
