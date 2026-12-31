"""Standalone free-threaded binding and lifecycle tests, run explicitly."""

import gc
import sys
import sysconfig
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

if not sysconfig.get_config_var('Py_GIL_DISABLED'):
    raise RuntimeError('these tests require a free-threaded CPython build')
if sys._is_gil_enabled():
    raise RuntimeError('the GIL must be disabled before importing the extension')

import libcarla_standin as native
from dispatch import dispatch_one


def test_import_keeps_gil_disabled():
    """Importing the extension must not enable the GIL."""
    assert not sys._is_gil_enabled()


def test_shared_actor_ownership_and_close_invalidation():
    """Episode and Python ownership keep an actor alive until both release it."""
    episode = native.Episode()
    actor = episode.actor()
    actor.increment()
    del actor
    gc.collect()
    assert episode.destroyed_actors() == 0
    actor = episode.actor()
    assert actor.value() == 1
    episode.close()
    assert episode.destroyed_actors() == 0
    with pytest.raises(RuntimeError, match='episode is closed'):
        actor.value()
    del actor
    gc.collect()
    assert episode.destroyed_actors() == 1
    episode.close()
    with pytest.raises(RuntimeError, match='episode is closed'):
        episode.actor()


def test_actor_invalidation_and_expired_episode():
    """Destroyed actors and actors with expired episodes reject access."""
    episode = native.Episode()
    actor = episode.actor()
    actor.destroy()
    with pytest.raises(RuntimeError, match='actor is destroyed'):
        actor.increment()
    del episode
    gc.collect()
    with pytest.raises(RuntimeError, match='episode has expired'):
        actor.value()


def test_concurrent_actor_updates():
    """Concurrent updates preserve every increment."""
    episode = native.Episode()
    actor = episode.actor()
    workers = 4
    iterations = 1000
    barrier = threading.Barrier(workers, timeout=5)

    def update():
        barrier.wait()
        for _ in range(iterations):
            actor.increment()

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(update) for _ in range(workers)]
        for future in futures:
            future.result(timeout=10)
    assert actor.value() == workers * iterations


def test_concurrent_close_and_actor_operations():
    """Actor operations racing close either succeed or report invalidation."""
    for _ in range(50):
        episode = native.Episode()
        actor = episode.actor()
        barrier = threading.Barrier(2, timeout=5)

        def update(actor=actor, barrier=barrier):
            barrier.wait()
            try:
                actor.increment()
            except RuntimeError as error:
                assert str(error) == 'episode is closed'

        with ThreadPoolExecutor(max_workers=2) as executor:
            future = executor.submit(update)
            barrier.wait()
            episode.close()
            future.result(timeout=5)
        with pytest.raises(RuntimeError, match='episode is closed'):
            actor.value()


def test_handoff_callback_exception_and_measurement_lifetime():
    """Caller-managed delivery propagates exceptions and retains measurements."""
    sensor = native.Sensor(2)
    try:
        sensor.emit(7)
        assert sensor.wait_ready(1, 2000)
        thread_ids = []
        retained = []

        def callback(measurement):
            thread_ids.append(threading.get_ident())
            retained.append(measurement)

        assert dispatch_one(sensor, callback)
        assert thread_ids == [threading.get_ident()]
        assert not dispatch_one(sensor, callback)
        sensor.emit(8)
        assert sensor.wait_ready(1, 2000)

        def fail(_measurement):
            raise LookupError('callback failure')

        with pytest.raises(LookupError, match='callback failure'):
            dispatch_one(sensor, fail)
        assert sensor.take() is None
    finally:
        sensor.stop()
    assert retained[0].sequence == 7


def test_bounded_queue_and_stop_discards_pending_events():
    """A full queue rejects events and stop discards undelivered events."""
    with pytest.raises(ValueError, match='capacity must be positive'):
        native.Sensor(0)
    sensor = native.Sensor(2)
    try:
        sensor.emit(1)
        sensor.emit(2)
        assert sensor.wait_ready(2, 2000)
        with pytest.raises(RuntimeError, match='queue is full'):
            sensor.emit(3)
        assert sensor.take().sequence == 1
        sensor.emit(3)
        assert sensor.wait_ready(2, 2000)
        sensor.stop()
        assert sensor.take() is None
        assert not sensor.wait_ready(1, 0)
        with pytest.raises(RuntimeError, match='sensor is stopped'):
            sensor.emit(4)
    finally:
        sensor.stop()


def test_wait_is_released_and_concurrent_stop_is_idempotent():
    """Stopping wakes waiters and concurrent stop calls all complete."""
    sensor = native.Sensor(1)
    entered = threading.Event()

    def wait():
        entered.set()
        return sensor.wait_ready(1, 10000)

    with ThreadPoolExecutor(max_workers=5) as executor:
        waiting = executor.submit(wait)
        assert entered.wait(5)
        stops = [executor.submit(sensor.stop) for _ in range(4)]
        for future in stops:
            future.result(timeout=5)
        assert not waiting.result(timeout=5)


def test_stopping_does_not_drain_an_inflight_python_callback():
    """A callback holding a removed measurement can finish after sensor stop."""
    sensor = native.Sensor(1)
    entered = threading.Event()
    release = threading.Event()
    delivered = []
    sensor.emit(11)
    assert sensor.wait_ready(1, 2000)

    def callback(measurement):
        entered.set()
        if not release.wait(5):
            raise TimeoutError('callback was not released')
        delivered.append(measurement.sequence)

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(dispatch_one, sensor, callback)
            try:
                assert entered.wait(5)
                sensor.stop()
                assert delivered == []
            finally:
                release.set()
            assert future.result(timeout=5)
        assert delivered == [11]
    finally:
        sensor.stop()


def test_emit_take_and_stop_race():
    """Concurrent production, consumption, and stop preserve shutdown state."""
    for _ in range(50):
        sensor = native.Sensor(4)
        barrier = threading.Barrier(3, timeout=5)

        def produce(sensor=sensor, barrier=barrier):
            barrier.wait()
            for sequence in range(100):
                try:
                    sensor.emit(sequence)
                except RuntimeError as error:
                    if str(error) == 'sensor is stopped':
                        return
                    assert str(error) == 'sensor queue is full'

        def consume(sensor=sensor, barrier=barrier):
            barrier.wait()
            for _ in range(100):
                sensor.take()

        with ThreadPoolExecutor(max_workers=2) as executor:
            producer = executor.submit(produce)
            consumer = executor.submit(consume)
            barrier.wait()
            sensor.stop()
            producer.result(timeout=5)
            consumer.result(timeout=5)
        assert sensor.take() is None
        with pytest.raises(RuntimeError, match='sensor is stopped'):
            sensor.emit(100)


def test_repeated_delivery_and_teardown():
    """Repeatedly start, receive, and stop without re-enabling the GIL."""
    for sequence in range(100):
        sensor = native.Sensor(1)
        sensor.emit(sequence)
        assert sensor.wait_ready(1, 2000)
        assert sensor.take().sequence == sequence
        sensor.stop()
    assert not sys._is_gil_enabled()
