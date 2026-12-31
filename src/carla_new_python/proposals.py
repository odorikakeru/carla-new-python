"""Hardware-independent controller proposal publication."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum, auto
from threading import Condition, Event, Thread, current_thread
from types import MappingProxyType
from typing import Literal, Protocol, TypeVar, overload

from .scheduling import FrameData

ProposalValue = TypeVar('ProposalValue')
ControllerResult = TypeVar('ControllerResult')


class _NoUpdate(Enum):
    TOKEN = auto()


NoUpdateType = _NoUpdate
"""The type of the unique no-update sentinel."""

NO_UPDATE = _NoUpdate.TOKEN
"""Skip publication for this invocation without publishing a payload."""


class ProposalRuntimeClosed(RuntimeError):
    """Raised when a closed proposal runtime cannot accept an operation."""


class StaleProposalError(RuntimeError):
    """Raised when a proposal belongs to an obsolete controller invocation."""


@dataclass(frozen=True, slots=True)
class ProposalSnapshot(Mapping[str, object]):
    """An immutable mapping of proposer names to current-frame values."""

    frame: FrameData
    _values: Mapping[str, object]

    def __getitem__(self, key: str) -> object:
        """Return the published value for a proposer."""
        return self._values[key]

    def __iter__(self) -> Iterator[str]:
        """Iterate over published proposer names in registration order."""
        return iter(self._values)

    def __len__(self) -> int:
        """Return the number of published proposals."""
        return len(self._values)


@dataclass(frozen=True, slots=True)
class _Cell:
    generation: int
    version: int
    value: object


@dataclass(slots=True)
class _Slot:
    name: str
    buffers: list[_Cell | None]
    read_index: int = 0
    write_lease: bool = False


@dataclass(frozen=True, slots=True)
class _Registration:
    slot: _Slot
    callback: Callable[..., object]
    advanced: bool


class _ProposalHandle(Protocol):
    _valid: bool


class _ProposalRuntime(Protocol):
    _condition: Condition

    def _publish(
        self,
        slot: _Slot,
        generation: int,
        value: object,
        proposal: _ProposalHandle | None,
    ) -> None: ...


class Proposal[ProposalValue]:
    """An advanced proposer's invocation-scoped publication handle."""

    def __init__(
        self,
        runtime: _ProposalRuntime,
        slot: _Slot,
        generation: int,
        ready: Event,
    ) -> None:
        """Bind a handle to one slot and controller invocation."""
        self._runtime = runtime
        self._slot = slot
        self._generation = generation
        self._ready = ready
        self._valid = True

    def update(self, value: ProposalValue) -> None:
        """Publish a value while this handle is valid."""
        if value is NO_UPDATE:
            raise TypeError('NO_UPDATE is only valid as a simple proposer return value')
        self._runtime._publish(self._slot, self._generation, value, self)
        self._ready.set()

    def _invalidate(self) -> None:
        with self._runtime._condition:
            self._valid = False
            self._runtime._condition.notify_all()


class ControllerRuntime[ControllerResult]:
    """Coordinate proposer slots and invoke one authoritative controller."""

    def __init__(
        self,
        controller: Callable[[FrameData, ProposalSnapshot], ControllerResult],
    ) -> None:
        """Create an independent runtime for one controlled entity."""
        if not callable(controller):
            raise TypeError('controller must be callable')
        self._controller = controller
        self._condition = Condition()
        self._slots: list[_Slot] = []
        self._registrations: list[_Registration] = []
        self._swapping = False
        self._active_invocation = False
        self._closed = False
        self._generation = 0
        self._published_generation = 0
        self._latest_frame_id: int | None = None
        self._active_threads: set[Thread] = set()

    @overload
    def register(
        self,
        name: str,
        callback: Callable[[FrameData], ProposalValue | NoUpdateType],
        *,
        mode: Literal['simple'] = 'simple',
    ) -> None: ...

    @overload
    def register(
        self,
        name: str,
        callback: Callable[[FrameData, Proposal[ProposalValue]], None],
        *,
        mode: Literal['advanced'],
    ) -> None: ...

    def register(
        self,
        name: str,
        callback: Callable[..., object],
        *,
        mode: str = 'simple',
    ) -> None:
        """Register one uniquely named simple or advanced proposer slot."""
        if not isinstance(name, str):
            raise TypeError('proposer name must be a string')
        if not name:
            raise ValueError('proposer name must not be empty')
        if not callable(callback):
            raise TypeError('proposer callback must be callable')
        if mode not in ('simple', 'advanced'):
            raise ValueError("mode must be 'simple' or 'advanced'")

        with self._condition:
            self._ensure_open()
            if self._active_invocation:
                raise RuntimeError('proposers cannot be registered during a controller invocation')
            if any(slot.name == name for slot in self._slots):
                raise ValueError(f'duplicate proposer name {name!r}')
            slot = _Slot(name, [None, None])
            self._slots.append(slot)
            self._registrations.append(_Registration(slot, callback, mode == 'advanced'))

    def run_frame(self, frame: FrameData) -> ControllerResult:
        """Run proposers, atomically publish their current-frame set, and call the controller."""
        if not isinstance(frame, FrameData):
            raise TypeError('frame must be a FrameData instance')
        generation = self._begin_invocation(frame)
        workers: list[tuple[Thread, Event, list[BaseException]]] = []
        result: list[ControllerResult] = []
        failures: list[BaseException] = []
        try:
            try:
                self._run_accepted_frame(frame, generation, workers, result, failures)
            except BaseException as exception:
                failures.append(exception)
        finally:
            try:
                failures.extend(self._join_proposers(workers))
            except BaseException as exception:
                failures.append(exception)
            failures.extend(exception for _, _, errors in workers for exception in errors)
            try:
                self._end_invocation()
            except BaseException as exception:
                failures.append(exception)

        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise BaseExceptionGroup('controller invocation failed', failures)
        return result[0]

    def _run_accepted_frame(
        self,
        frame: FrameData,
        generation: int,
        workers: list[tuple[Thread, Event, list[BaseException]]],
        result: list[ControllerResult],
        failures: list[BaseException],
    ) -> None:
        try:
            self._start_proposers(frame, generation, workers)
        except BaseException as exception:
            failures.append(exception)
            return

        with self._condition:
            self._latest_frame_id = frame.frame_id

        try:
            for _, ready, _ in workers:
                ready.wait()
            snapshot = self._publish_generation(frame, generation)
            result.append(self._controller(frame, snapshot))
        except BaseException as exception:
            failures.append(exception)

    def _start_proposers(
        self,
        frame: FrameData,
        generation: int,
        workers: list[tuple[Thread, Event, list[BaseException]]],
    ) -> None:
        for registration in self._registrations:
            ready = Event()
            failures: list[BaseException] = []
            worker = Thread(
                target=self._run_proposer,
                args=(registration, frame, generation, ready, failures),
                name=f'carla-proposer-{registration.slot.name}',
            )
            with self._condition:
                self._active_threads.add(worker)
            workers.append((worker, ready, failures))
            worker.start()

    def _join_proposers(
        self,
        workers: list[tuple[Thread, Event, list[BaseException]]],
    ) -> list[BaseException]:
        failures: list[BaseException] = []
        for worker, _, _ in workers:
            while worker.ident is not None:
                try:
                    worker.join()
                except BaseException as exception:
                    failures.append(exception)
                else:
                    break
            with self._condition:
                self._active_threads.discard(worker)
        return failures

    def shutdown(self) -> None:
        """Close registration and publication, then wait for active work to finish."""
        with self._condition:
            if current_thread() in self._active_threads:
                raise RuntimeError('proposal runtime cannot shut down from its own callback')
            self._closed = True
            self._condition.notify_all()
            while self._active_invocation or any(slot.write_lease for slot in self._slots):
                self._condition.wait()

    def is_current_thread_worker(self) -> bool:
        """Return whether the caller participates in an active invocation."""
        with self._condition:
            return current_thread() in self._active_threads

    def _run_proposer(
        self,
        registration: _Registration,
        frame: FrameData,
        generation: int,
        ready: Event,
        failures: list[BaseException],
    ) -> None:
        with self._condition:
            self._active_threads.add(current_thread())
        proposal = (
            Proposal(self, registration.slot, generation, ready) if registration.advanced else None
        )
        try:
            if registration.advanced:
                result = registration.callback(frame, proposal)
                if result is not None:
                    raise TypeError('advanced proposer callbacks must return None')
            else:
                value = registration.callback(frame)
                if value is not NO_UPDATE:
                    self._publish(registration.slot, generation, value, None)
        except BaseException as exception:
            failures.append(exception)
        finally:
            if proposal is not None:
                proposal._invalidate()
            ready.set()
            with self._condition:
                self._active_threads.discard(current_thread())
                self._condition.notify_all()

    def _publish(
        self,
        slot: _Slot,
        generation: int,
        value: object,
        proposal: _ProposalHandle | None,
    ) -> None:
        acquired = False
        try:
            with self._condition:
                while self._swapping or slot.write_lease:
                    self._condition.wait()
                if proposal is not None and not proposal._valid:
                    raise RuntimeError('proposal handle is no longer valid')
                if (
                    not self._active_invocation
                    or generation != self._generation
                    or generation <= self._published_generation
                ):
                    raise StaleProposalError(
                        'proposal belongs to an obsolete controller invocation'
                    )
                acquired = True
                slot.write_lease = True
            write_index = 1 - slot.read_index
            current = slot.buffers[write_index]
            version = (
                1 if current is None or current.generation != generation else current.version + 1
            )
            slot.buffers[write_index] = _Cell(generation, version, value)
        finally:
            if acquired:
                with self._condition:
                    slot.write_lease = False
                    self._condition.notify_all()

    def _publish_generation(self, frame: FrameData, generation: int) -> ProposalSnapshot:
        with self._condition:
            self._swapping = True
            self._condition.notify_all()
            try:
                while any(slot.write_lease for slot in self._slots):
                    self._condition.wait()
                values: dict[str, object] = {}
                for slot in self._slots:
                    slot.read_index = 1 - slot.read_index
                    cell = slot.buffers[slot.read_index]
                    if cell is not None and cell.generation == generation:
                        values[slot.name] = cell.value
                self._published_generation = generation
                return ProposalSnapshot(frame, MappingProxyType(values))
            finally:
                self._swapping = False
                self._condition.notify_all()

    def _begin_invocation(self, frame: FrameData) -> int:
        with self._condition:
            while self._active_invocation and not self._closed:
                self._condition.wait()
            self._ensure_open()
            if self._latest_frame_id is not None and frame.frame_id < self._latest_frame_id:
                raise StaleProposalError('controller frame is older than the latest invocation')
            self._latest_frame_id = frame.frame_id
            self._active_invocation = True
            self._active_threads.add(current_thread())
            self._generation += 1
            return self._generation

    def _end_invocation(self) -> None:
        invariant_error: RuntimeError | None = None
        with self._condition:
            leased_slots = tuple(slot.name for slot in self._slots if slot.write_lease)
            if leased_slots:
                invariant_error = RuntimeError(
                    f'controller invocation ended with active write leases: {leased_slots!r}'
                )
            elif self._swapping:
                invariant_error = RuntimeError('controller invocation ended during a buffer swap')
            self._active_threads.discard(current_thread())
            self._active_invocation = False
            self._condition.notify_all()
        if invariant_error is not None:
            raise invariant_error

    def _ensure_open(self) -> None:
        if self._closed:
            raise ProposalRuntimeClosed('proposal runtime is closed')
