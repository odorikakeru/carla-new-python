"""Demonstrate caller-managed delivery of native measurements."""

from collections.abc import Callable

from libcarla_standin import Measurement, Sensor


def dispatch_one(sensor: Sensor, callback: Callable[[Measurement], None]) -> bool:
    """Deliver one available measurement on the calling thread, if present."""
    measurement = sensor.take()
    if measurement is None:
        return False
    callback(measurement)
    return True
