"""Explore coordinated shutdown for caller-managed sensor delivery."""

from collections.abc import Callable
from threading import Condition, get_ident
from typing import Protocol

from libcarla_standin import Measurement


class EventSource(Protocol):
    """Operations required from the experimental native event source."""

    def take(self) -> Measurement | None:
        """Remove one ready measurement, if available."""
        ...

    def stop(self) -> None:
        """Stop the source and discard undelivered measurements."""
        ...


class DrainingDispatch:
    """Experimental admission and drain boundary around a stand-in sensor."""

    def __init__(self, sensor: EventSource) -> None:
        """Create an open dispatcher that does not own callback worker threads."""
        self._sensor = sensor
        self._condition = Condition()
        self._closing = False
        self._stopping_sensor = False
        self._sensor_stopped = False
        self._active: dict[int, int] = {}

    def dispatch_one(self, callback: Callable[[Measurement], None]) -> bool:
        """Invoke a callback on this thread if an event is available and admitted."""
        thread_id = get_ident()
        with self._condition:
            if self._closing:
                raise RuntimeError('dispatcher is closing')
            measurement = self._sensor.take()
            if measurement is None:
                return False
            self._active[thread_id] = self._active.get(thread_id, 0) + 1

        try:
            callback(measurement)
        finally:
            with self._condition:
                count = self._active[thread_id] - 1
                if count:
                    self._active[thread_id] = count
                else:
                    del self._active[thread_id]
                self._condition.notify_all()
        return True

    def stop(self) -> None:
        """Close admission, stop the sensor, and drain admitted callbacks."""
        with self._condition:
            if get_ident() in self._active:
                raise RuntimeError('cannot stop from an active callback')
            self._closing = True
            while not self._sensor_stopped:
                if self._stopping_sensor:
                    self._condition.wait()
                    continue
                self._stopping_sensor = True
                break
            else:
                self._condition.wait_for(lambda: not self._active)
                return

        try:
            self._sensor.stop()
        except BaseException:
            with self._condition:
                self._stopping_sensor = False
                self._condition.notify_all()
            raise

        with self._condition:
            self._sensor_stopped = True
            self._stopping_sensor = False
            self._condition.notify_all()
            self._condition.wait_for(lambda: not self._active)
