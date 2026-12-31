"""Exercise one native binding module in a fresh Python process."""

from __future__ import annotations

import gc
import importlib
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier


def verify(module_name: str) -> None:
    """Verify binding behavior against one module in a fresh interpreter."""
    gil_enabled = getattr(sys, '_is_gil_enabled', None)
    if gil_enabled is None:
        raise RuntimeError('run this experiment with CPython 3.15')
    if gil_enabled():
        raise RuntimeError('run this experiment with a free-threaded CPython build')

    module = importlib.import_module(module_name)
    if gil_enabled():
        raise AssertionError(f'{module_name} import enabled the GIL')

    module.reset_destroyed()
    value = module.make_object(17)
    assert value.value() == 17
    value.set_value(23)
    assert value.value() == 23
    del value
    gc.collect()
    assert module.destroyed() == 1

    assert module.invoke_callback(lambda argument: argument + 1, 41) == 42

    def failing_callback(_argument: int) -> int:
        raise LookupError('synthetic callback failure')

    try:
        module.invoke_callback(failing_callback, 0)
    except LookupError as error:
        assert str(error) == 'synthetic callback failure'
    else:
        raise AssertionError('Python callback exception was not preserved')

    try:
        module.raise_native_error()
    except RuntimeError as error:
        assert str(error) == 'synthetic native failure'
    else:
        raise AssertionError('native std::runtime_error was not translated')

    worker_count = 4
    barrier = Barrier(worker_count)

    def run_native_call() -> int:
        barrier.wait()
        return module.overlap_probe(100)

    module.reset_call_counts()
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        results = list(executor.map(lambda _: run_native_call(), range(worker_count)))
    maximum_overlap = max(results)
    assert maximum_overlap >= 2, f'native calls did not overlap: {maximum_overlap}'
    assert not gil_enabled(), f'{module_name} re-enabled the GIL during the test'

    print(
        f'{module_name}: import OK; free-threading retained; ownership, callback, '
        f'exception translation OK; maximum simultaneous native calls={maximum_overlap}'
    )


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit(f'usage: {sys.argv[0]} MODULE_NAME')
    verify(sys.argv[1])
