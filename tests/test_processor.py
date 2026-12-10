"""Processor contract tests for filtering, aggregation, rules, and anomalies."""
from datetime import datetime, timezone

import pytest

from edge.processing.processor import Processor


def test_unknown_device_raises_value_error():
    with pytest.raises(ValueError, match="bilinmeyen cihaz"):
        Processor().process("zz99", 1, 1_800_000_000, {"t": 22})


def test_schema_skips_unknown_and_non_numeric_but_accepts_bool():
    result = Processor().process(
        "th01", 1, 1_800_000_000,
        {"t": True, "h": "41", "unknown": 4},
    )
    assert [(r.metric, r.value) for r in result.readings] == [("temperature", 1.0)]


def test_non_finite_and_out_of_range_values_do_not_enter_aggregates():
    processor = Processor()
    result = processor.process("th01", 1, 1_800_000_000, {"t": 200, "h": float("nan")})
    assert [(r.metric, r.flag) for r in result.readings] == [("temperature", "out_of_range")]
    assert result.aggregates == []
    assert processor.flush(1_800_000_060) == []


def test_deadband_filters_small_changes_and_same_value():
    processor = Processor()
    rows = [
        processor.process("th01", counter, 1_800_000_000 + counter, {"t": value}).readings
        for counter, value in enumerate((20.0, 20.05, 20.2), start=1)
    ]
    assert [[r.value for r in row] for row in rows] == [[20.0], [], [20.2]]


def test_aggregate_counts_values_before_deadband_and_flushes_closed_minutes():
    processor = Processor()
    t0 = 1_800_000_000
    first = processor.process("th01", 1, t0, {"t": 20.0})
    second = processor.process("th01", 2, t0 + 1, {"t": 20.02})
    assert len(first.readings) == 1
    assert second.readings == []
    aggregate = processor.flush((t0 // 60 + 1) * 60)[0]
    assert (aggregate.device_id, aggregate.metric, aggregate.count) == ("th01", "temperature", 2)
    assert aggregate.avg == 20.01
    assert aggregate.min == 20.0
    assert aggregate.max == 20.02


def test_later_minute_closes_previous_aggregate_in_process_output():
    processor = Processor()
    t0 = 1_800_000_000 // 60 * 60
    processor.process("th01", 1, t0 + 2, {"h": 40})
    result = processor.process("th01", 2, t0 + 60, {"h": 42})
    assert len(result.aggregates) == 1
    assert result.aggregates[0].minute == t0
    assert result.aggregates[0].count == 1


def test_zscore_marks_anomaly_and_emits_warning():
    processor = Processor()
    t0 = 1_800_000_000
    for i, value in enumerate((20, 21, 19, 20, 21, 19, 20, 21, 19, 20), start=1):
        processor.process("th01", i, t0 + i, {"t": value})
    result = processor.process("th01", 11, t0 + 11, {"t": 40})
    reading = next(r for r in result.readings if r.metric == "temperature")
    alert = next(a for a in result.alerts if a.rule == "anomaly")
    assert reading.flag == "anomaly"
    assert alert.level == "warning"


def test_temperature_rule_is_edge_triggered_and_rearms_after_normal_value():
    processor = Processor()
    t0 = 1_800_000_000
    results = [
        processor.process("th01", i, t0 + i, {"t": value})
        for i, value in enumerate((29, 31, 31, 29, 31), start=1)
    ]
    alerts = [a for result in results for a in result.alerts if a.rule == "temp_high"]
    assert len(alerts) == 2
    assert all(a.level == "critical" for a in alerts)


def test_heart_rate_rule_uses_warning_level():
    result = Processor().process("hr01", 1, 1_800_000_000, {"bpm": 121})
    alert = next(a for a in result.alerts if a.rule == "hr_high")
    assert alert.level == "warning"


def test_night_intrusion_uses_turkey_local_time_and_latest_states():
    processor = Processor()
    # 21:30 UTC is 00:30 the next day in Türkiye.
    ts = int(datetime(2025, 1, 1, 21, 30, tzinfo=timezone.utc).timestamp())
    processor.process("dr01", 1, ts, {"o": 1})
    result = processor.process("mo01", 1, ts + 1, {"m": 1})
    alerts = [a for a in result.alerts if a.rule == "night_intrusion"]
    assert len(alerts) == 1
    assert alerts[0].level == "critical"


def test_night_intrusion_rearms_when_condition_clears():
    processor = Processor()
    ts = int(datetime(2025, 1, 1, 21, 30, tzinfo=timezone.utc).timestamp())
    results = [
        processor.process("dr01", 1, ts, {"o": 1}),
        processor.process("mo01", 1, ts + 1, {"m": 1}),
        processor.process("mo01", 2, ts + 2, {"m": 0}),
        processor.process("mo01", 3, ts + 3, {"m": 1}),
    ]
    alerts = [a for result in results for a in result.alerts if a.rule == "night_intrusion"]
    assert len(alerts) == 2
