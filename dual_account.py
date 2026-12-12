"""Run two isolated one-hour booking workers for a shared two-hour window."""

from __future__ import annotations

import argparse
import asyncio
import copy
import os
import re
import sys
from pathlib import Path

import yaml
from dotenv import dotenv_values

from main import LIVE_CONFIRMATION, ROOT, load_config
from ui_server import load_settings


ACCOUNT_KEYS = ("PORTAL_USERNAME", "PORTAL_PASSWORD", "CONTACT_PHONE")


def parse_window(value: str) -> tuple[str, str]:
    match = re.fullmatch(r"(0[8-9]|1\d|2[0-1]):00-(1\d|2[0-2]):00", value)
    if not match:
        raise ValueError("Window must look like 14:00-16:00 within 08:00-22:00")
    start, end = int(match.group(1)), int(match.group(2))
    if end != start + 2:
        raise ValueError("Window must contain exactly two consecutive hours")
    return f"{start:02d}:00-{start + 1:02d}:00", f"{start + 1:02d}:00-{end:02d}:00"


def selected_window(settings: dict, override: str | None) -> tuple[str, str]:
    if override:
        return parse_window(override)
    first = next((group for group in settings["time_groups"] if group["enabled"]), None)
    if first is None or len(first["slots"]) != 2:
        raise ValueError("Enable a two-hour window in the UI or pass --window")
    return tuple(first["slots"])


def write_lane_configs(settings: dict, slots: tuple[str, str]) -> tuple[Path, Path]:
    output = ROOT / "data" / "dual_account"
    output.mkdir(parents=True, exist_ok=True)
    paths = []
    for label, slot, profile in (
        ("first", slots[0], "data/edge_profile"),
        ("second", slots[1], "data/edge_profile_second"),
    ):
        config = copy.deepcopy(load_config())
        booking = config["booking"]
        booking["venue_priority"] = settings["venue_priority"]
        booking["time_groups"] = [{"name": label, "priority": 1, "slots": [slot]}]
        booking["max_successful_bookings"] = 1
        booking["parallel_consecutive_bookings"] = False
        booking["minimum_available_venues_before_first_booking"] = 1
        # A stalled login must not prevent the other account from taking over.
        config["portal"]["login_wait_seconds"] = 60
        config["browser"]["profile_dir"] = profile
        path = output / f"{label}.yaml"
        path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
        paths.append(path)
    return paths[0], paths[1]


def account_environment(path: Path, label: str, live: bool) -> dict[str, str]:
    if not path.is_file():
        raise ValueError(f"{label} account file does not exist: {path}")
    values = dotenv_values(path)
    missing = [key for key in ACCOUNT_KEYS if not str(values.get(key) or "").strip()]
    if missing:
        raise ValueError(f"{label} account file is missing: {', '.join(missing)}")
    env = os.environ.copy()
    for key in (*ACCOUNT_KEYS, "LIVE_BOOKING_CONFIRM"):
        env.pop(key, None)
    env.update({key: str(values[key]) for key in ACCOUNT_KEYS})
    if live:
        env["LIVE_BOOKING_CONFIRM"] = LIVE_CONFIRMATION
    env["BOOKING_LOG_DIR"] = str(ROOT / "data" / "dual_account" / label / "logs")
    # Both workers share screenshots/, so only the first performs retention.
    env["BOOKING_SKIP_SCREENSHOT_CLEANUP"] = "0" if label == "first" else "1"
    return env


async def _stream(label: str, process: asyncio.subprocess.Process) -> list[str]:
    assert process.stdout is not None
    lines = []
    async for line in process.stdout:
        value = line.decode(errors="replace").rstrip()
        lines.append(value)
        print(f"[{label}] {value}", flush=True)
    return lines


def takeover_candidate(codes: list[int], outputs: list[list[str]]) -> tuple[int, int] | None:
    """Return (successful worker, failed worker) only when no booking is ambiguous."""
    winners = [index for index, code in enumerate(codes) if code == 0]
    losers = [index for index, code in enumerate(codes) if code != 0]
    if len(winners) != 1 or len(losers) != 1:
        return None
    failed_output = "\n".join(outputs[losers[0]])
    uncertain_markers = (
        "BOOKING_SUCCESS", "PARALLEL_BOOKING_SUCCESS", "code=0 message=success",
        "request_sent=true", "SUBMISSION_TIMEOUT_UNCONFIRMED",
        "API submission response timed out", "Could not reconcile",
    )
    if any(marker in failed_output for marker in uncertain_markers):
        return None
    return winners[0], losers[0]


def write_takeover_config(failed_config: Path, successful_config: Path) -> Path:
    config = yaml.safe_load(failed_config.read_text(encoding="utf-8"))
    successful = yaml.safe_load(successful_config.read_text(encoding="utf-8"))
    config["browser"]["profile_dir"] = successful["browser"]["profile_dir"]
    path = failed_config.parent / "takeover.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


async def run_pair(args: argparse.Namespace) -> int:
    settings = load_settings()
    slots = selected_window(settings, args.window)
    configs = write_lane_configs(settings, slots)
    if args.check:
        print(f"Two isolated workers ready: first={slots[0]}, second={slots[1]}")
        return 0
    if args.live and os.getenv("LIVE_BOOKING_CONFIRM") != LIVE_CONFIRMATION:
        raise ValueError("Set LIVE_BOOKING_CONFIRM before using --live")
    environments = (
        account_environment(ROOT / ".env", "first", args.live),
        account_environment(ROOT / ".env.second", "second", args.live),
    )
    if environments[0]["PORTAL_USERNAME"] == environments[1]["PORTAL_USERNAME"]:
        raise ValueError("The two workers must use different portal accounts")
    processes = []
    try:
        for label, config, env in zip(("first", "second"), configs, environments):
            command = [sys.executable, str(ROOT / "main.py"), "--config", str(config)]
            if args.run_now:
                command.append("--run-now")
            elif settings["release_delay_seconds"]:
                command.extend(["--release-delay-seconds", str(settings["release_delay_seconds"])])
            if args.live:
                command.append("--live")
            else:
                command.append("--once")
            process = await asyncio.create_subprocess_exec(
                *command, cwd=str(ROOT), env=env,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            processes.append((label, process))
        outputs = await asyncio.gather(*(_stream(label, process) for label, process in processes))
        codes = await asyncio.gather(*(process.wait() for _, process in processes))
        print(f"Worker exit codes: first={codes[0]}, second={codes[1]}")
        if all(code == 0 for code in codes):
            return 0
        candidate = takeover_candidate(codes, outputs) if args.live else None
        if candidate is None:
            print("Takeover skipped: no single confirmed winner and safe failed hour")
            return 1
        winner, loser = candidate
        label = ("first", "second")[winner]
        failed_label = ("first", "second")[loser]
        takeover_config = write_takeover_config(configs[loser], configs[winner])
        takeover_env = environments[winner].copy()
        takeover_env["BOOKING_SKIP_SCREENSHOT_CLEANUP"] = "1"
        takeover_env["BOOKING_LOG_DIR"] = str(ROOT / "data" / "dual_account" / "takeover" / "logs")
        print(f"[{label}] Taking over the {failed_label} hour with the successful account")
        takeover = await asyncio.create_subprocess_exec(
            sys.executable, str(ROOT / "main.py"), "--config", str(takeover_config),
            "--run-now", "--live", cwd=str(ROOT), env=takeover_env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        processes.append(("takeover", takeover))
        await _stream("takeover", takeover)
        takeover_code = await takeover.wait()
        print(f"Takeover exit code: {takeover_code}")
        return 0 if takeover_code == 0 else 1
    finally:
        for _, process in processes:
            if process.returncode is None:
                process.terminate()
        await asyncio.gather(*(process.wait() for _, process in processes), return_exceptions=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Two-account badminton booking test")
    parser.add_argument("--window", help="Two-hour window, for example 14:00-16:00")
    parser.add_argument("--check", action="store_true", help="Validate lane setup without opening browsers")
    parser.add_argument("--run-now", action="store_true", help="Start immediately")
    parser.add_argument("--live", action="store_true", help="Create real bookings with both accounts")
    args = parser.parse_args()
    try:
        return asyncio.run(run_pair(args))
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
