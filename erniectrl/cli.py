from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Optional, Sequence

from erniectrl.config import load_config
from erniectrl.diagnostics import DiagnosticStore, build_diagnostic_report
from erniectrl.eta import ProgressReporter, TimingStore
from erniectrl.models import AuthError, ErnieError
from erniectrl.service import ErnieService, serialize


def _error_payload(err: Exception) -> dict[str, Any]:
    code = err.__class__.__name__
    hint = "Run 'erniectrl --help' for usage."
    if code == "AuthError":
        hint = (
            "Run 'erniectrl auth login', 'erniectrl auth login --email <email>', "
            "or 'erniectrl auth configure --account <num> --api-key <key>'."
        )
    elif code == "NotFoundError":
        hint = "Verify the ID or run 'erniectrl sync' first."
    elif code == "GuardrailError":
        hint = "Approve the draft first with 'erniectrl drafts approve <id>'."
    elif code == "ValidationError":
        hint = "Check your input values and bounds."
    elif code == "TransportError":
        hint = "Check network/API key or use '--transport mock' for offline testing."
    return {
        "ok": False,
        "error_code": code,
        "message": str(err),
        "hint": hint,
    }


def _emit(data: Any, as_json: bool, compact: bool = False) -> None:
    if as_json:
        print(
            json.dumps(
                {"ok": True, "data": serialize(data)},
                separators=(",", ":") if compact else None,
                indent=None if compact else 2,
            )
        )
        return
    if isinstance(data, dict) and "headline" in data:
        lines: list[str] = [str(data["headline"])]
        breakdown = data.get("breakdown")
        if isinstance(breakdown, list) and breakdown:
            for item in breakdown:
                lines.append(f"  - {item}")
        alerts = data.get("alerts")
        if isinstance(alerts, list) and alerts:
            lines.append("Alerts:")
            for alert in alerts:
                if isinstance(alert, dict):
                    lines.append(f"  - {alert.get('message') or alert.get('title') or alert}")
                else:
                    lines.append(f"  - {alert}")
        open_perks = data.get("open_perks")
        if isinstance(open_perks, list) and open_perks:
            lines.append("Open perks:")
            for perk in open_perks:
                if isinstance(perk, dict):
                    lines.append(f"  - {perk.get('title') or perk.get('perk_id') or perk}")
                else:
                    lines.append(f"  - {perk}")
        if data.get("sync_warning"):
            lines.append(f"Warning ({data.get('freshness_status', 'stale')}): {data['sync_warning']}")
        elif data.get("cached_offline"):
            lines.append("Note: showing cached offline data.")
        print("\n".join(lines))
        return
    print(json.dumps(serialize(data), indent=2))


def _prompt_password(hide_password: bool = False) -> str:
    if hide_password:
        return getpass.getpass("Octopus Energy password: ")
    sys.stderr.write("Octopus Energy password (visible): ")
    sys.stderr.flush()
    return sys.stdin.readline().rstrip("\r\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="erniectrl", description="Ernie — Octopus Energy UK assistant CLI")
    parser.add_argument("--data-dir", default=None, help="Override data directory")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output structured JSON")
    parser.add_argument("--compact", action="store_true", help="Compact JSON output")
    parser.add_argument("--progress", action="store_true", help="Emit NDJSON progress events to stderr")

    sub = parser.add_subparsers(dest="command", required=True)

    # auth
    auth_p = sub.add_parser("auth", help="Manage authentication")
    auth_sub = auth_p.add_subparsers(dest="auth_cmd", required=True)
    auth_cfg = auth_sub.add_parser("configure", help="Configure account and API key")
    auth_cfg.add_argument("--account", required=True)
    auth_cfg.add_argument("--api-key", required=True)
    auth_cfg.add_argument("--transport", choices=["auto", "api", "mock"], default="auto")
    auth_cfg.add_argument("--api-base-url", default="")
    auth_cfg.add_argument("--mpan", default="")
    auth_cfg.add_argument("--elec-serial", default="")
    auth_cfg.add_argument("--mprn", default="")
    auth_cfg.add_argument("--gas-serial", default="")
    auth_login = auth_sub.add_parser("login", help="Login with Octopus Energy (native browser or email/password)")
    auth_login.add_argument("--email", default="")
    auth_login.add_argument("--account", default="")
    auth_login.add_argument("--transport", choices=["auto", "api", "mock"], default="auto")
    auth_login.add_argument("--password-stdin", action="store_true")
    auth_login.add_argument(
        "--hide-password",
        action="store_true",
        help="Hide password characters when prompting interactively (uses getpass)",
    )
    auth_login.add_argument("--timeout", type=int, default=300)
    auth_login.add_argument("--channel", default=None)
    auth_sub.add_parser("status", help="Show auth status")
    auth_browser = auth_sub.add_parser("browser-login", help="Login via Playwright browser")
    auth_browser.add_argument("--timeout", type=int, default=300)
    auth_browser.add_argument("--channel", default=None)
    auth_browser.add_argument("--account", default="")
    auth_browser.add_argument("--transport", choices=["auto", "api", "mock"], default="auto")
    auth_recover = auth_sub.add_parser("recover", help="Recover session from existing Chrome profile")
    auth_recover.add_argument("--channel", default=None)
    auth_recover.add_argument("--account", default="")
    auth_recover.add_argument("--transport", choices=["auto", "api", "mock"], default="auto")
    auth_sub.add_parser("logout", help="Clear stored credentials")

    # sync
    sync_p = sub.add_parser("sync", help="Sync account data")
    sync_p.add_argument("--scope", choices=["all", "account", "usage", "bills", "tariffs", "perks", "autopay"], default="all")
    sync_p.add_argument("--days", type=int, default=30)
    sync_p.add_argument("--force", action="store_true", help="Force sync even if cached data is fresh")

    # status
    status_p = sub.add_parser("status", help="Account health and freshness status")
    status_p.add_argument("--refresh", action="store_true", help="Force refresh before reporting status")

    # explain
    exp_p = sub.add_parser("explain", help="Plain American English explanations")
    exp_sub = exp_p.add_subparsers(dest="explain_cmd", required=True)
    exp_sum = exp_sub.add_parser("summary", help="Explain overall account summary")
    exp_sum.add_argument("--refresh", action="store_true")
    exp_bill = exp_sub.add_parser("bill", help="Explain a bill")
    exp_bill.add_argument("bill_id", nargs="?", default=None)
    exp_bill.add_argument("--refresh", action="store_true")
    exp_usage = exp_sub.add_parser("usage", help="Explain usage")
    exp_usage.add_argument("--period", choices=["day", "week", "month"], default="week")
    exp_usage.add_argument("--refresh", action="store_true")
    exp_tar = exp_sub.add_parser("tariff", help="Explain current tariffs")
    exp_tar.add_argument("--refresh", action="store_true")
    exp_bal = exp_sub.add_parser("balance", help="Explain current balance")
    exp_bal.add_argument("--refresh", action="store_true")

    # account
    acct_p = sub.add_parser("account", help="Account commands")
    acct_sub = acct_p.add_subparsers(dest="account_cmd", required=True)
    acct_sub.add_parser("show", help="Show account snapshot")

    # bills
    bills_p = sub.add_parser("bills", help="Bills commands")
    bills_sub = bills_p.add_subparsers(dest="bills_cmd", required=True)
    bills_sub.add_parser("list", help="List bills")
    bills_dl = bills_sub.add_parser("download", help="Show bill details")
    bills_dl.add_argument("bill_id")

    # usage
    usage_p = sub.add_parser("usage", help="Usage commands")
    usage_sub = usage_p.add_subparsers(dest="usage_cmd", required=True)
    usage_list = usage_sub.add_parser("list", help="List usage intervals")
    usage_list.add_argument("--fuel", choices=["elec", "gas"], default=None)
    usage_list.add_argument("--days", type=int, default=7)
    usage_graph = usage_sub.add_parser("graph", help="Generate usage graph (ASCII, SVG, HTML)")
    usage_graph.add_argument("--period", choices=["day", "week", "month"], default="week")
    usage_graph.add_argument("--fuel", choices=["all", "elec", "gas"], default="all")
    usage_graph.add_argument("--granularity", choices=["auto", "half-hour", "hour", "day"], default="auto")
    usage_graph.add_argument("--refresh", action="store_true")
    usage_graph.add_argument("--out", default=None)

    # tariffs
    tar_p = sub.add_parser("tariffs", help="Tariff commands")
    tar_sub = tar_p.add_subparsers(dest="tariffs_cmd", required=True)
    tar_sub.add_parser("current", help="Show current tariffs")
    tar_sub.add_parser("quotes", help="Show tariff quotes")

    # perks
    perks_p = sub.add_parser("perks", help="Perks commands")
    perks_sub = perks_p.add_subparsers(dest="perks_cmd", required=True)
    perks_sub.add_parser("list", help="List perks")
    perks_opt = perks_sub.add_parser("opt-in", help="Opt in to a Saving Session")
    perks_opt.add_argument("session_id")
    perks_sub.add_parser("wheel-spin", help="Spin the Wheel of Fortune")

    # dreo
    dreo_p = sub.add_parser("dreo", help="Dreo smart heater commands")
    dreo_sub = dreo_p.add_subparsers(dest="dreo_cmd", required=True)
    dreo_cfg = dreo_sub.add_parser("configure", help="Configure Dreo Cloud credentials")
    dreo_cfg.add_argument("--email", required=True)
    dreo_cfg.add_argument("--region", choices=["EU", "UK", "US"], default="EU")
    dreo_cfg.add_argument("--transport", choices=["auto", "cloud", "mock"], default="auto")
    dreo_sub.add_parser("status", help="Show Dreo heater status")

    # saving-sessions
    ss_p = sub.add_parser("saving-sessions", help="Autonomous Saving Session heater automation")
    ss_sub = ss_p.add_subparsers(dest="saving_sessions_cmd", required=True)
    ss_sub.add_parser("status", help="Show Saving Session runs and heater states")
    ss_run = ss_sub.add_parser("run", help="Run one idempotent Saving Session reconciliation tick")
    ss_run.add_argument("--now", default=None, help="Override current UTC timestamp (ISO-8601)")
    ss_run.add_argument("--dry-run", action="store_true", help="Evaluate actions without changing heaters")

    # meter
    meter_p = sub.add_parser("meter", help="Meter reading commands")
    meter_sub = meter_p.add_subparsers(dest="meter_cmd", required=True)
    meter_draft = meter_sub.add_parser("draft-reading", help="Draft a meter reading")
    meter_draft.add_argument("--fuel", choices=["elec", "gas"], required=True)
    meter_draft.add_argument("--value", type=float, required=True)

    # autopay
    ap_p = sub.add_parser("autopay", help="AutoPay commands")
    ap_sub = ap_p.add_subparsers(dest="autopay_cmd", required=True)
    ap_draft = ap_sub.add_parser("draft-change", help="Draft an AutoPay change")
    ap_draft.add_argument("--amount", type=float, required=True)
    ap_draft.add_argument("--day", type=int, default=None)

    # payment
    pay_p = sub.add_parser("payment", help="One-off payment commands")
    pay_sub = pay_p.add_subparsers(dest="payment_cmd", required=True)
    pay_draft = pay_sub.add_parser("draft-oneoff", help="Draft a one-off payment")
    pay_draft.add_argument("--amount", type=float, required=True)

    # refund
    ref_p = sub.add_parser("refund", help="Refund commands")
    ref_sub = ref_p.add_subparsers(dest="refund_cmd", required=True)
    ref_draft = ref_sub.add_parser("draft-request", help="Draft a refund request")
    ref_draft.add_argument("--amount", type=float, required=True)

    # tariff
    tsw_p = sub.add_parser("tariff", help="Tariff switch commands")
    tsw_sub = tsw_p.add_subparsers(dest="tariff_cmd", required=True)
    tsw_draft = tsw_sub.add_parser("draft-switch", help="Draft a tariff switch")
    tsw_draft.add_argument("--code", required=True)

    # drafts
    dr_p = sub.add_parser("drafts", help="Manage action drafts")
    dr_sub = dr_p.add_subparsers(dest="drafts_cmd", required=True)
    dr_list = dr_sub.add_parser("list", help="List drafts")
    dr_list.add_argument("--status", choices=["pending", "approved", "rejected", "executed", "failed"], default=None)
    dr_show = dr_sub.add_parser("show", help="Show a draft")
    dr_show.add_argument("id")
    dr_app = dr_sub.add_parser("approve", help="Approve a draft")
    dr_app.add_argument("id")
    dr_rej = dr_sub.add_parser("reject", help="Reject a draft")
    dr_rej.add_argument("id")
    dr_rej.add_argument("--reason", default="")
    dr_exec = dr_sub.add_parser("execute", help="Execute an approved draft")
    dr_exec.add_argument("id")

    # briefing
    br_p = sub.add_parser("briefing", help="Briefings and alerts")
    br_sub = br_p.add_subparsers(dest="briefing_cmd", required=True)
    br_weekly = br_sub.add_parser("weekly", help="Weekly digest")
    br_weekly.add_argument("--refresh", action="store_true")
    br_watch = br_sub.add_parser("watch", help="Watch alerts")
    br_watch.add_argument("--refresh", action="store_true")

    # audit
    au_p = sub.add_parser("audit", help="Audit log")
    au_sub = au_p.add_subparsers(dest="audit_cmd", required=True)
    au_list = au_sub.add_parser("list", help="List audit entries")
    au_list.add_argument("--limit", type=int, default=20)

    # inspect
    ins_p = sub.add_parser("inspect", help="Inspect portal via Playwright")
    ins_p.add_argument("--out", default="./inspect_output")

    # doctor
    doc_p = sub.add_parser("doctor", help="Run local diagnostics")
    doc_p.add_argument("--last-error", action="store_true", help="Show only the last recorded error")

    # estimate
    est_p = sub.add_parser("estimate", help="Estimate operation duration")
    est_p.add_argument("operation")
    est_p.add_argument(
        "--scope",
        choices=["all", "account", "bills", "usage", "tariffs", "perks"],
        default="all",
    )

    return parser


def _dispatch(args: argparse.Namespace, service: ErnieService) -> Any:
    cmd = args.command
    if cmd == "auth":
        if args.auth_cmd == "configure":
            return service.configure_auth(
                args.account,
                args.api_key,
                args.transport,
                api_base_url=args.api_base_url,
                electricity_mpan=args.mpan,
                electricity_serial=args.elec_serial,
                gas_mprn=args.mprn,
                gas_serial=args.gas_serial,
            )
        if args.auth_cmd == "login":
            if args.email:
                if args.password_stdin:
                    password = sys.stdin.read().strip()
                else:
                    password = os.environ.get("ERNIE_PASSWORD") or _prompt_password(
                        hide_password=args.hide_password,
                    )
                if not password:
                    raise AuthError("Password is required for auth login.")
                return service.login_with_password(
                    email=args.email,
                    password=password,
                    account_number=args.account,
                    transport=args.transport,
                )
            return service.browser_login(
                timeout_seconds=args.timeout,
                channel=args.channel,
                account_number=args.account,
                transport=args.transport,
            )
        if args.auth_cmd == "status":
            return service.auth_status()
        if args.auth_cmd == "browser-login":
            return service.browser_login(
                timeout_seconds=args.timeout,
                channel=args.channel,
                account_number=args.account,
                transport=args.transport,
            )
        if args.auth_cmd == "recover":
            return service.recover_browser_session(
                channel=args.channel,
                account_number=args.account,
                transport=args.transport,
            )
        if args.auth_cmd == "logout":
            return service.auth_logout()
    if cmd == "sync":
        reporter = ProgressReporter(enabled=getattr(args, "progress", False))
        return service.sync(
            scope=args.scope,
            days=args.days,
            force=getattr(args, "force", False),
            progress_callback=reporter.emit if reporter.enabled else None,
        )
    if cmd == "status":
        return service.status(
            refresh=getattr(args, "refresh", False),
            compact=getattr(args, "compact", False),
        )
    if cmd == "explain":
        compact = getattr(args, "compact", False)
        refresh = getattr(args, "refresh", False)
        if args.explain_cmd == "summary":
            return service.explain_summary(compact=compact, refresh=refresh)
        if args.explain_cmd == "bill":
            return service.explain_bill(args.bill_id, compact=compact, refresh=refresh)
        if args.explain_cmd == "usage":
            return service.explain_usage(args.period, compact=compact, refresh=refresh)
        if args.explain_cmd == "tariff":
            return service.explain_tariff(compact=compact, refresh=refresh)
        if args.explain_cmd == "balance":
            return service.explain_balance(compact=compact, refresh=refresh)
    if cmd == "account":
        return service.get_account()
    if cmd == "bills":
        if args.bills_cmd == "list":
            return service.list_bills()
        return service.explain_bill(args.bill_id)
    if cmd == "usage":
        if args.usage_cmd == "graph":
            return service.usage_graph(
                period=args.period,
                fuel=args.fuel,
                granularity=args.granularity,
                refresh=args.refresh,
                out_dir=args.out,
            )
        return service.list_usage(fuel=args.fuel, days=args.days)
    if cmd == "tariffs":
        return service.current_tariffs()
    if cmd == "perks":
        if args.perks_cmd == "list":
            return service.list_perks()
        if args.perks_cmd == "opt-in":
            return service.opt_in_perk(args.session_id)
        return service.wheel_spin()
    if cmd == "dreo":
        from dataclasses import asdict
        from erniectrl.config import save_config
        from erniectrl.saving_sessions import build_dreo_transport

        if args.dreo_cmd == "configure":
            service.config.dreo_email = args.email
            service.config.dreo_region = args.region
            service.config.dreo_transport = args.transport
            save_config(service.config)
            return {
                "dreo_email": service.config.dreo_email,
                "dreo_region": service.config.dreo_region,
                "dreo_transport": service.config.dreo_transport,
            }
        dreo = build_dreo_transport(service.config)
        return [asdict(h) for h in dreo.list_heaters()]
    if cmd == "saving-sessions":
        from erniectrl.saving_sessions import (
            SavingSessionController,
            build_dreo_transport,
            parse_iso_utc,
            parse_saving_session_windows,
        )

        dreo = build_dreo_transport(service.config)
        controller = SavingSessionController(
            store=service.store,
            dreo_transport=dreo,
            fetch_windows=lambda: parse_saving_session_windows(service.store.list_perks()),
            opt_in_callback=service.opt_in_perk,
        )
        if args.saving_sessions_cmd == "status":
            return controller.status()
        now_dt = parse_iso_utc(args.now) if args.now else None
        return controller.tick(now=now_dt, dry_run=bool(args.dry_run))
    if cmd == "meter":
        return service.draft_meter_reading(args.fuel, args.value)
    if cmd == "autopay":
        return service.draft_autopay_change(args.amount, args.day)
    if cmd == "payment":
        return service.draft_oneoff_payment(args.amount)
    if cmd == "refund":
        return service.draft_refund_request(args.amount)
    if cmd == "tariff":
        return service.draft_tariff_switch(args.code)
    if cmd == "drafts":
        if args.drafts_cmd == "list":
            return service.list_drafts(args.status)
        if args.drafts_cmd == "show":
            return service.show_draft(args.id)
        if args.drafts_cmd == "approve":
            return service.approve_draft(args.id)
        if args.drafts_cmd == "reject":
            return service.reject_draft(args.id, args.reason)
        if args.drafts_cmd == "execute":
            return service.execute_draft(args.id)
    if cmd == "briefing":
        refresh = getattr(args, "refresh", False)
        if args.briefing_cmd == "weekly":
            return service.briefing_weekly(refresh=refresh)
        return service.briefing_watch(refresh=refresh)
    if cmd == "audit":
        return service.list_audit(args.limit)
    if cmd == "inspect":
        return service.inspect_portal(args.out)
    if cmd == "doctor":
        return service.doctor(last_error_only=args.last_error)
    if cmd == "estimate":
        return service.estimate(operation=args.operation, scope=args.scope)
    raise ValueError(f"Unsupported command: {cmd}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    parser = _build_parser()
    args = parser.parse_args(argv)
    config = load_config(data_dir=Path(args.data_dir) if args.data_dir else None)
    start = time.monotonic()
    service: Optional[ErnieService] = None
    try:
        service = ErnieService(config=config)
        result = _dispatch(args, service)
        elapsed_ms = int((time.monotonic() - start) * 1000)
        if args.command not in {"doctor", "estimate", "auth"}:
            try:
                TimingStore(config.data_dir).record(args.command, elapsed_ms)
            except Exception:
                pass
        _emit(result, as_json=args.as_json, compact=getattr(args, "compact", False))
        return 0
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - start) * 1000)
        report = build_diagnostic_report(
            exc,
            config=config,
            argv=raw_argv,
            elapsed_ms=elapsed_ms,
        )
        try:
            DiagnosticStore(config.data_dir).append(report)
        except Exception:
            pass
        if args.as_json:
            payload = {
                "ok": False,
                "error_id": report.error_id,
                "error_code": report.error_code,
                "category": report.category,
                "message": report.message,
                "root_cause": report.root_cause,
                "hint": report.hint,
                "elapsed_ms": report.elapsed_ms,
                "context": report.context,
                "copy_paste_report": report.copy_paste_report,
            }
            print(json.dumps(payload, indent=2))
        else:
            print(report.copy_paste_report, file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()


if __name__ == "__main__":
    raise SystemExit(main())
