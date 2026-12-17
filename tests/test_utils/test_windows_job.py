"""A Windows job holds a subprocess tree and ends all of it when closed."""

lazy import ctypes
lazy from typing import Any

lazy import pytest

lazy from overture.utils.windows_job import WindowsJob

JOB = 11
PROCESS = 22


class Function:
    """A DLL function that records its calls and returns a set answer."""

    def __init__(self, name: str, calls: list[tuple[str, tuple[Any, ...]]]) -> None:
        self._name = name
        self._calls = calls
        self.answer = 1
        self.argtypes: tuple[type, ...] = ()
        self.restype: type | None = None

    def __call__(self, *args: Any) -> int:
        self._calls.append((self._name, args))
        return self.answer


class Library:
    """Both Windows libraries the job uses, where every call succeeds."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.CreateJobObjectW = self._function("CreateJobObjectW", JOB)
        self.SetInformationJobObject = self._function("SetInformationJobObject")
        self.OpenProcess = self._function("OpenProcess", PROCESS)
        self.AssignProcessToJobObject = self._function("AssignProcessToJobObject")
        self.CloseHandle = self._function("CloseHandle")
        self.NtResumeProcess = self._function("NtResumeProcess", 0)

    def _function(self, name: str, answer: int = 1) -> Function:
        function = Function(name, self.calls)
        function.answer = answer
        return function

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def closed(self) -> list[int]:
        return [args[0] for name, args in self.calls if name == "CloseHandle"]


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch) -> Library:
    """Stand in for the Windows half of ctypes, which other systems lack."""
    library = Library()

    def load(_name: str, *, use_last_error: bool) -> Library:
        assert use_last_error
        return library

    def last_error() -> int:
        return 5

    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", last_error, raising=False)
    monkeypatch.setattr(ctypes, "WinError", OSError, raising=False)
    return library


def test_a_process_resumes_inside_a_job_that_ends_with_it(library: Library) -> None:
    job = WindowsJob(1234)

    assert library.names() == [
        "CreateJobObjectW",
        "SetInformationJobObject",
        "OpenProcess",
        "AssignProcessToJobObject",
        "NtResumeProcess",
        "CloseHandle",
    ]
    assert library.calls[2][1][2] == 1234
    assert library.calls[3][1] == (JOB, PROCESS)
    assert library.closed() == [PROCESS]

    job.close()
    job.close()
    assert library.closed() == [PROCESS, JOB]


@pytest.mark.parametrize(
    ("function", "answer", "closed"),
    [
        ("CreateJobObjectW", 0, []),
        ("SetInformationJobObject", 0, [JOB]),
        ("OpenProcess", 0, [JOB]),
        ("AssignProcessToJobObject", 0, [PROCESS, JOB]),
        ("NtResumeProcess", -1, [PROCESS, JOB]),
    ],
)
def test_a_refused_step_closes_every_handle_it_opened(
    library: Library, function: str, answer: int, closed: list[int]
) -> None:
    getattr(library, function).answer = answer

    with pytest.raises(OSError, match=r"5|Failed to resume"):
        WindowsJob(1234)

    assert library.closed() == closed
