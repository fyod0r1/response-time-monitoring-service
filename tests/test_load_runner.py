from scripts.run_load_test import aggregate_summaries, compare_baseline


def summary(*, rate: float, p95: float, errors: float = 0) -> dict:
    return {
        "metrics": {
            "http_reqs": {"values": {"rate": rate}},
            "post_event_duration": {
                "values": {"med": p95 / 2, "p(95)": p95, "p(99)": p95 * 1.2}
            },
            "request_errors": {"values": {"rate": errors}},
            "unexpected_responses": {"values": {"count": errors}},
        }
    }


def test_load_summary_uses_median_samples_and_worst_error_rate() -> None:
    aggregate = aggregate_summaries(
        [summary(rate=100, p95=20), summary(rate=80, p95=30), summary(rate=90, p95=25)]
    )
    assert aggregate["http_requests_per_second"] == 90
    assert aggregate["post_event_p95_ms"] == 25
    assert aggregate["request_error_rate"] == 0


def test_baseline_comparison_only_applies_to_matching_host(capsys) -> None:
    result = {
        "fingerprint_id": "current",
        "aggregate": {"post_event_p95_ms": 130, "http_requests_per_second": 75},
    }
    baseline = {
        "status": "established",
        "fingerprint_id": "other",
        "aggregate": {"post_event_p95_ms": 100, "http_requests_per_second": 100},
    }
    assert compare_baseline(result, baseline) == []
    assert "fingerprint differs" in capsys.readouterr().out

    baseline["fingerprint_id"] = "current"
    assert compare_baseline(result, baseline) == [
        "POST /api/events p95 regressed by more than 25%",
        "HTTP throughput regressed by more than 20%",
    ]
