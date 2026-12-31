"""Exercise the experimental callback shutdown boundary explicitly."""

import os
import subprocess
import sys
import sysconfig
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

if not sysconfig.get_config_var('Py_GIL_DISABLED') or sys._is_gil_enabled():
    raise RuntimeError('these tests require CPython with the GIL disabled')

import libcarla_standin as native
from shutdown import DrainingDispatch


def ready_sensor(*values):
    """Create a sensor and wait until all requested events are available."""
    sensor = native.Sensor(len(values))
    for value in values:
        sensor.emit(value)
    if not sensor.wait_ready(len(values), 2000):
        sensor.stop()
        raise TimeoutError('sensor did not produce events')
    return sensor


def test_stop_drains_admitted_callback_and_rejects_new_delivery():
    """Stop waits for admission to finish and rejects further dispatch."""
    sensor = ready_sensor(1, 2)
    stop_started = threading.Event()

    class TrackedSensor:
        def take(self):
            return sensor.take()

        def stop(self):
            stop_started.set()
            sensor.stop()

    dispatcher = DrainingDispatch(TrackedSensor())
    entered = threading.Event()
    release = threading.Event()
    stopped = threading.Event()

    def callback(_measurement):
        entered.set()
        if not release.wait(5):
            raise TimeoutError('callback was not released')

    def stop():
        dispatcher.stop()
        stopped.set()

    with ThreadPoolExecutor(max_workers=2) as executor:
        delivery = executor.submit(dispatcher.dispatch_one, callback)
        try:
            assert entered.wait(5)
            stopping = executor.submit(stop)
            assert stop_started.wait(5)
            assert not stopped.wait(0.1)
            with pytest.raises(RuntimeError, match='dispatcher is closing'):
                dispatcher.dispatch_one(callback)
        finally:
            release.set()
        assert delivery.result(timeout=5)
        stopping.result(timeout=5)
    assert stopped.is_set()
    assert sensor.take() is None
    dispatcher.stop()


def test_exception_releases_admission():
    """Callback errors propagate without preventing a later stop."""
    sensor = ready_sensor(1)
    dispatcher = DrainingDispatch(sensor)

    def fail(_measurement):
        raise LookupError('callback failure')

    with pytest.raises(LookupError, match='callback failure'):
        dispatcher.dispatch_one(fail)
    dispatcher.stop()
    with pytest.raises(RuntimeError, match='dispatcher is closing'):
        dispatcher.dispatch_one(fail)


def test_callback_exception_unblocks_a_waiting_stop():
    """A callback error releases admission even while another thread drains."""
    sensor = ready_sensor(1)
    entered = threading.Event()
    release = threading.Event()
    stop_started = threading.Event()

    class TrackedSensor:
        def take(self):
            return sensor.take()

        def stop(self):
            stop_started.set()
            sensor.stop()

    dispatcher = DrainingDispatch(TrackedSensor())

    def fail(_measurement):
        entered.set()
        if not release.wait(5):
            raise TimeoutError('callback was not released')
        raise LookupError('callback failure')

    with ThreadPoolExecutor(max_workers=2) as executor:
        delivery = executor.submit(dispatcher.dispatch_one, fail)
        try:
            assert entered.wait(5)
            stopping = executor.submit(dispatcher.stop)
            assert stop_started.wait(5)
            assert not stopping.done()
        finally:
            release.set()
        with pytest.raises(LookupError, match='callback failure'):
            delivery.result(timeout=5)
        stopping.result(timeout=5)


def test_callback_stop_is_rejected_without_deadlock():
    """A callback cannot synchronously wait for its own completion."""
    sensor = ready_sensor(1)
    dispatcher = DrainingDispatch(sensor)

    def callback(_measurement):
        with pytest.raises(RuntimeError, match='cannot stop from an active callback'):
            dispatcher.stop()

    assert dispatcher.dispatch_one(callback)
    dispatcher.stop()


def test_nested_dispatch_retains_outer_admission():
    """Returning from a nested callback must not release its outer callback."""
    sensor = ready_sensor(1, 2)
    dispatcher = DrainingDispatch(sensor)

    def outer(_measurement):
        assert dispatcher.dispatch_one(lambda _nested: None)
        with pytest.raises(RuntimeError, match='cannot stop from an active callback'):
            dispatcher.stop()

    assert dispatcher.dispatch_one(outer)
    dispatcher.stop()


def test_stop_racing_take_drains_the_admitted_delivery():
    """A take already inside admission cannot escape shutdown accounting."""
    sensor = ready_sensor(1)
    taking = threading.Event()
    allow_take = threading.Event()
    stop_started = threading.Event()
    entered = threading.Event()
    release = threading.Event()

    class PausingSensor:
        def take(self):
            taking.set()
            if not allow_take.wait(5):
                raise TimeoutError('take was not released')
            return sensor.take()

        def stop(self):
            stop_started.set()
            sensor.stop()

    dispatcher = DrainingDispatch(PausingSensor())

    def callback(_measurement):
        entered.set()
        if not release.wait(5):
            raise TimeoutError('callback was not released')

    with ThreadPoolExecutor(max_workers=2) as executor:
        delivery = executor.submit(dispatcher.dispatch_one, callback)
        try:
            assert taking.wait(5)
            stopping = executor.submit(dispatcher.stop)
            allow_take.set()
            assert entered.wait(5)
            assert stop_started.wait(5)
            assert not stopping.done()
        finally:
            allow_take.set()
            release.set()
        assert delivery.result(timeout=5)
        stopping.result(timeout=5)


def test_reentrant_stop_during_external_stop():
    """An active callback cannot join an external stopper waiting for it."""
    sensor = ready_sensor(1)
    stop_started = threading.Event()

    class TrackedSensor:
        def take(self):
            return sensor.take()

        def stop(self):
            stop_started.set()
            sensor.stop()

    dispatcher = DrainingDispatch(TrackedSensor())
    entered = threading.Event()
    attempt = threading.Event()
    callback_done = threading.Event()

    def callback(_measurement):
        entered.set()
        if not attempt.wait(5):
            raise TimeoutError('reentrant stop was not released')
        with pytest.raises(RuntimeError, match='cannot stop from an active callback'):
            dispatcher.stop()
        callback_done.set()

    with ThreadPoolExecutor(max_workers=2) as executor:
        delivery = executor.submit(dispatcher.dispatch_one, callback)
        try:
            assert entered.wait(5)
            stopping = executor.submit(dispatcher.stop)
            assert stop_started.wait(5)
        finally:
            attempt.set()
        assert delivery.result(timeout=5)
        stopping.result(timeout=5)
    assert callback_done.is_set()


def test_sensor_stop_failure_retries_without_reopening_admission():
    """A failed source stop is visible and a subsequent stop can retry."""
    sensor = ready_sensor(1)

    class FailingOnce:
        failed = False

        def take(self):
            return sensor.take()

        def stop(self):
            if not self.failed:
                self.failed = True
                raise RuntimeError('sensor stop failed')
            sensor.stop()

    dispatcher = DrainingDispatch(FailingOnce())
    try:
        with pytest.raises(RuntimeError, match='sensor stop failed'):
            dispatcher.stop()
        with pytest.raises(RuntimeError, match='dispatcher is closing'):
            dispatcher.dispatch_one(lambda _measurement: None)
        dispatcher.stop()
    finally:
        sensor.stop()


def test_concurrent_stop_callers_wait_for_all_callbacks():
    """Each concurrent stop returns only after all callbacks complete."""
    sensor = ready_sensor(1, 2)
    dispatcher = DrainingDispatch(sensor)
    entered = threading.Barrier(3, timeout=5)
    release = threading.Event()
    finished = []

    def callback(measurement):
        entered.wait()
        if not release.wait(5):
            raise TimeoutError('callback was not released')
        finished.append(measurement.sequence)

    with ThreadPoolExecutor(max_workers=4) as executor:
        deliveries = [executor.submit(dispatcher.dispatch_one, callback) for _ in range(2)]
        try:
            entered.wait()
            stops = [executor.submit(dispatcher.stop) for _ in range(2)]
            assert not any(future.done() for future in stops)
        finally:
            release.set()
        for future in deliveries:
            assert future.result(timeout=5)
        for future in stops:
            future.result(timeout=5)
    assert sorted(finished) == [1, 2]


def test_explicit_shutdown_before_interpreter_exit():
    """A fresh interpreter can drain an active callback and exit normally."""
    experiment = Path(__file__).resolve().parent
    code = """
import sys
import threading
import libcarla_standin as native
from shutdown import DrainingDispatch
assert not sys._is_gil_enabled()
sensor = native.Sensor(1)
stop_started = threading.Event()
class TrackedSensor:
    def take(self):
        return sensor.take()
    def stop(self):
        stop_started.set()
        sensor.stop()
dispatcher = DrainingDispatch(TrackedSensor())
sensor.emit(1)
assert sensor.wait_ready(1, 2000)
entered = threading.Event()
release = threading.Event()
errors = []
def callback(event):
    entered.set()
    if not release.wait(5):
        errors.append("callback timed out")
thread = threading.Thread(target=dispatcher.dispatch_one, args=(callback,))
thread.start()
assert entered.wait(5)
stopper = threading.Thread(target=dispatcher.stop)
stopper.start()
assert stop_started.wait(5)
release.set()
stopper.join(timeout=5)
thread.join(timeout=5)
assert not stopper.is_alive()
assert not thread.is_alive()
assert not errors
assert not sys._is_gil_enabled()
print("explicit shutdown completed")
"""
    paths = [str(experiment), *sys.path]
    env = os.environ.copy()
    env['PYTHONPATH'] = os.pathsep.join(path for path in paths if path)
    result = subprocess.run(
        [sys.executable, '-c', code],
        capture_output=True,
        check=True,
        env=env,
        text=True,
        timeout=15,
    )
    assert result.stdout.strip() == 'explicit shutdown completed'
    assert result.stderr == ''
