"""Pure-Python telemetry filters, minute aggregates, rules, and anomaly detection."""
from __future__ import annotations

import math
import statistics
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass

from common.devices import DEVICES, METRICS
from common.models import Aggregate, Alert, ProcessOutput, Reading

_TR_OFFSET_SEC = 3 * 60 * 60
_DAY_SEC = 24 * 60 * 60
_Z_WINDOW = 60
_Z_MIN_SAMPLES = 10
_Z_THRESHOLD = 3.0


@dataclass
class _MinuteStats:
    total: float = 0.0
    minimum: float = math.inf
    maximum: float = -math.inf
    count: int = 0

    def add(self, value: float) -> None:
        self.total += value
        self.minimum = min(self.minimum, value)
        self.maximum = max(self.maximum, value)
        self.count += 1


class Processor:
    """Stateful processor; input time is supplied by the caller for deterministic use."""

    def __init__(self) -> None:
        self._history: dict[tuple[str, str], deque[float]] = defaultdict(
            lambda: deque(maxlen=_Z_WINDOW)
        )
        self._last_emitted: dict[tuple[str, str], float] = {}
        self._minutes: dict[tuple[str, str], dict[int, _MinuteStats]] = defaultdict(dict)
        self._closed_through: dict[tuple[str, str], int] = {}
        self._latest_binary: dict[str, float] = {}
        self._rule_active: dict[tuple[str, str], bool] = {}

    def process(self, device_id: str, counter: int, ts: int, payload: dict) -> ProcessOutput:
        """Process one decrypted telemetry payload and return newly produced records."""
        device = DEVICES.get(device_id)
        if device is None:
            raise ValueError(f"bilinmeyen cihaz: {device_id}")

        output = ProcessOutput()
        for key, raw_value in payload.items():
            if key not in device.keys or key not in METRICS:
                continue
            if isinstance(raw_value, bool):
                value = float(int(raw_value))
            elif isinstance(raw_value, (int, float)):
                value = float(raw_value)
            else:
                continue
            if not math.isfinite(value):
                continue

            metric = METRICS[key]
            metric_name = metric.name
            state_key = (device_id, metric_name)
            reading_id = f"{device_id}:{counter}:{metric_name}"

            if value < metric.min or value > metric.max:
                output.readings.append(Reading(
                    id=reading_id, device_id=device_id, ts=ts, metric=metric_name,
                    value=value, flag="out_of_range",
                ))
                continue

            z_score: float | None = None
            if metric.zscore:
                history = self._history[state_key]
                if len(history) >= _Z_MIN_SAMPLES:
                    deviation = statistics.pstdev(history)
                    if deviation > 0:
                        z_score = abs(value - statistics.fmean(history)) / deviation
                history.append(value)
                if z_score is not None and z_score > _Z_THRESHOLD:
                    output.alerts.append(self._alert(
                        device_id, ts, "anomaly", "warning",
                        f"{device.name}: {metric_name} değeri olağandışı ({value:g}, z={z_score:.2f})",
                    ))

            # Aggregate every valid sample, before deadband filtering.
            self._add_to_minute(state_key, device_id, metric_name, ts, value, output.aggregates)

            if key == "m":
                self._latest_binary["motion"] = value
            elif key == "o":
                self._latest_binary["door"] = value

            if key == "t":
                active = value > 30
                if self._transition(("temp_high", device_id), active):
                    output.alerts.append(self._alert(
                        device_id, ts, "temp_high", "critical",
                        f"{device.room.capitalize()} sıcaklığı {value:.1f} °C (> 30)",
                    ))
            elif key == "bpm":
                active = value > 120
                if self._transition(("hr_high", device_id), active):
                    output.alerts.append(self._alert(
                        device_id, ts, "hr_high", "warning", f"Nabız {value:.0f} bpm (> 120)",
                    ))

            if self._is_night(ts):
                intrusion = (
                    self._latest_binary.get("motion") == 1
                    and self._latest_binary.get("door") == 1
                )
            else:
                intrusion = False
            if self._transition(("night_intrusion", "home"), intrusion):
                output.alerts.append(self._alert(
                    device_id, ts, "night_intrusion", "critical",
                    "Gece saatinde hareket ve açık kapı algılandı",
                ))

            last_value = self._last_emitted.get(state_key)
            unchanged = last_value is not None and (
                value == last_value if metric.deadband == 0
                else abs(value - last_value) < metric.deadband
            )
            is_anomaly = z_score is not None and z_score > _Z_THRESHOLD
            if unchanged and not is_anomaly:
                continue

            output.readings.append(Reading(
                id=reading_id, device_id=device_id, ts=ts, metric=metric_name,
                value=value, flag="anomaly" if is_anomaly else None,
            ))
            self._last_emitted[state_key] = value

        return output

    def flush(self, now: int) -> list[Aggregate]:
        """Close and return all minute buckets strictly earlier than ``now``'s minute."""
        cutoff = now // 60 * 60
        aggregates: list[Aggregate] = []
        for state_key in list(self._minutes):
            for minute in sorted(m for m in self._minutes[state_key] if m < cutoff):
                stats = self._minutes[state_key].pop(minute)
                self._closed_through[state_key] = max(minute, self._closed_through.get(state_key, -1))
                aggregates.append(self._aggregate(state_key, minute, stats))
        return sorted(aggregates, key=lambda a: (a.minute, a.device_id, a.metric))

    def _add_to_minute(
        self, state_key: tuple[str, str], device_id: str, metric_name: str,
        ts: int, value: float, output: list[Aggregate],
    ) -> None:
        minute = ts // 60 * 60
        buckets = self._minutes[state_key]
        for previous in sorted(m for m in buckets if m < minute):
            stats = buckets.pop(previous)
            self._closed_through[state_key] = max(previous, self._closed_through.get(state_key, -1))
            output.append(self._aggregate(state_key, previous, stats))
        if minute <= self._closed_through.get(state_key, -1):
            return
        buckets.setdefault(minute, _MinuteStats()).add(value)

    @staticmethod
    def _aggregate(state_key: tuple[str, str], minute: int, stats: _MinuteStats) -> Aggregate:
        device_id, metric_name = state_key
        return Aggregate(
            device_id=device_id, minute=minute, metric=metric_name,
            avg=round(stats.total / stats.count, 2), min=stats.minimum,
            max=stats.maximum, count=stats.count,
        )

    def _transition(self, key: tuple[str, str], active: bool) -> bool:
        was_active = self._rule_active.get(key, False)
        self._rule_active[key] = active
        return active and not was_active

    @staticmethod
    def _alert(device_id: str, ts: int, rule: str, level: str, message: str) -> Alert:
        return Alert(
            id=uuid.uuid4().hex, device_id=device_id, ts=ts,
            rule=rule, level=level, message=message,
        )

    @staticmethod
    def _is_night(ts: int) -> bool:
        local_hour = ((ts + _TR_OFFSET_SEC) % _DAY_SEC) // 3600
        return local_hour >= 22 or local_hour < 6
