from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = ROOT / "compose.load.yaml"
BASELINE_FILE = ROOT / "performance" / "baseline.json"


def command(
    *args: str,
    env: dict[str, str] | None = None,
    check: bool = True,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=ROOT,
        env=env,
        check=check,
        text=True,
        capture_output=capture,
    )


def docker_fingerprint(compose: tuple[str, ...], env: dict[str, str]) -> dict[str, Any]:
    info_result = command(
        "docker", "info", "--format", "{{json .}}", env=env, capture=True
    )
    info = json.loads(info_result.stdout)
    images: dict[str, str] = {}
    for service in ("api", "postgres", "worker", "k6"):
        container_id = command(*compose, "ps", "-q", service, env=env, capture=True).stdout.strip()
        if not container_id:
            continue
        images[service] = command(
            "docker", "inspect", "--format", "{{.Image}}", container_id,
            env=env, capture=True,
        ).stdout.strip()
    images["k6"] = command(
        "docker",
        "image",
        "inspect",
        "--format",
        "{{.Id}}",
        "grafana/k6:0.57.0",
        env=env,
        capture=True,
    ).stdout.strip()
    return {
        "architecture": info.get("Architecture"),
        "cpus": info.get("NCPU"),
        "docker_server": info.get("ServerVersion"),
        "memory_bytes": info.get("MemTotal"),
        "operating_system": info.get("OperatingSystem"),
        "python": platform.python_version(),
        "images": images,
    }


def fingerprint_id(fingerprint: dict[str, Any]) -> str:
    encoded = json.dumps(fingerprint, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:16]


def metric(summary: dict[str, Any], name: str, value: str) -> float:
    return float(summary["metrics"][name]["values"][value])


def aggregate_summaries(summaries: list[dict[str, Any]]) -> dict[str, float]:
    return {
        "http_requests_per_second": statistics.median(
            metric(item, "http_reqs", "rate") for item in summaries
        ),
        "post_event_p50_ms": statistics.median(
            metric(item, "post_event_duration", "med") for item in summaries
        ),
        "post_event_p95_ms": statistics.median(
            metric(item, "post_event_duration", "p(95)") for item in summaries
        ),
        "post_event_p99_ms": statistics.median(
            metric(item, "post_event_duration", "p(99)") for item in summaries
        ),
        "request_error_rate": max(
            metric(item, "request_errors", "rate") for item in summaries
        ),
        "unexpected_responses": sum(
            metric(item, "unexpected_responses", "count") for item in summaries
        ),
    }


def compare_baseline(result: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    if baseline.get("status") != "established":
        print("No established baseline; result is informational.")
        return []
    if baseline.get("fingerprint_id") != result["fingerprint_id"]:
        print("Baseline fingerprint differs; result is informational.")
        return []
    if baseline.get("configuration") != result.get("configuration"):
        print("Baseline load configuration differs; result is informational.")
        return []

    current = result["aggregate"]
    expected = baseline["aggregate"]
    failures = []
    if current["post_event_p95_ms"] > expected["post_event_p95_ms"] * 1.25:
        failures.append("POST /api/events p95 regressed by more than 25%")
    if current["http_requests_per_second"] < expected["http_requests_per_second"] * 0.80:
        failures.append("HTTP throughput regressed by more than 20%")
    return failures


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run isolated HTTP load regression checks")
    parser.add_argument("--seed-count", type=int, default=50_000)
    parser.add_argument("--vus", type=int, default=20)
    parser.add_argument("--warmup-seconds", type=int, default=20)
    parser.add_argument("--sample-seconds", type=int, default=60)
    parser.add_argument("--samples", type=int, default=3)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compare-baseline", action="store_true")
    mode.add_argument("--accept-baseline", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if min(args.seed_count, args.vus, args.warmup_seconds, args.sample_seconds, args.samples) < 1:
        raise ValueError("All load-test numeric options must be positive")
    if shutil.which("docker") is None:
        raise RuntimeError("Docker is required for the isolated load test")

    run_token = uuid.uuid4().hex[:10]
    project = f"response-pulse-load-{run_token}"
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    result_dir = ROOT / "test-results" / "load" / f"{timestamp}-{run_token}"
    result_dir.mkdir(parents=True, exist_ok=False)
    environment = os.environ.copy()
    environment.update(
        {
            "LOAD_RESULTS_DIR": str(result_dir.resolve()),
            "LOAD_SEED_COUNT": str(args.seed_count),
        }
    )
    compose = ("docker", "compose", "-f", str(COMPOSE_FILE), "-p", project)
    exit_code = 0

    try:
        command(
            *compose,
            "up",
            "--build",
            "--detach",
            "--wait",
            "postgres",
            "api",
            "worker",
            env=environment,
        )
        command(*compose, "run", "--rm", "seed", env=environment)

        command(
            *compose, "run", "--rm",
            "-e", f"DURATION={args.warmup_seconds}s",
            "-e", f"VUS={args.vus}",
            "-e", f"RUN_ID=warmup-{run_token}",
            "-e", "SUMMARY_PATH=/results/warmup.json",
            "k6", "run", "--quiet", "/scripts/scenario.js",
            env=environment,
            check=False,
        )

        summaries = []
        for index in range(args.samples):
            name = f"sample-{index + 1}"
            completed = command(
                *compose, "run", "--rm",
                "-e", f"DURATION={args.sample_seconds}s",
                "-e", f"VUS={args.vus}",
                "-e", f"RUN_ID={name}-{run_token}",
                "-e", f"SUMMARY_PATH=/results/{name}.json",
                "k6", "run", "--quiet", "/scripts/scenario.js",
                env=environment,
                check=False,
            )
            exit_code = max(exit_code, completed.returncode)
            summaries.append(json.loads((result_dir / f"{name}.json").read_text(encoding="utf-8")))

        verification = command(
            *compose, "run", "--rm", "seed", "python", "scripts/verify_load_database.py",
            env=environment, capture=True,
        )
        database_counts = json.loads(verification.stdout.strip().splitlines()[-1])
        fingerprint = docker_fingerprint(compose, environment)
        result = {
            "created_at": datetime.now(UTC).isoformat(),
            "fingerprint": fingerprint,
            "fingerprint_id": fingerprint_id(fingerprint),
            "configuration": {
                "seed_count": args.seed_count,
                "vus": args.vus,
                "warmup_seconds": args.warmup_seconds,
                "sample_seconds": args.sample_seconds,
                "samples": args.samples,
            },
            "database": database_counts,
            "aggregate": aggregate_summaries(summaries),
        }
        (result_dir / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(json.dumps(result["aggregate"], indent=2, sort_keys=True))

        correctness_failures = []
        if result["aggregate"]["request_error_rate"] != 0:
            correctness_failures.append("load scenario observed request errors")
        if result["aggregate"]["unexpected_responses"] != 0:
            correctness_failures.append("load scenario observed unexpected responses")

        if args.accept_baseline:
            baseline = {
                "status": "established",
                "accepted_at": result["created_at"],
                "fingerprint": fingerprint,
                "fingerprint_id": result["fingerprint_id"],
                "configuration": result["configuration"],
                "aggregate": result["aggregate"],
            }
            BASELINE_FILE.write_text(
                json.dumps(baseline, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
        elif args.compare_baseline:
            baseline = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
            correctness_failures.extend(compare_baseline(result, baseline))

        if correctness_failures:
            for failure in correctness_failures:
                print(f"FAIL: {failure}", file=sys.stderr)
            exit_code = 1
        print(f"Load result: {result_dir / 'result.json'}")
        return exit_code
    finally:
        command(
            *compose, "down", "--volumes", "--remove-orphans",
            env=environment, check=False,
        )


if __name__ == "__main__":
    sys.exit(main())
