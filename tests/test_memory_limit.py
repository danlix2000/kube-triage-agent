"""Tests of the memory limit that tests/conftest.py sets for the test process."""

import resource
import sys

import pytest

from tests.conftest import MEMORY_LIMIT_BYTES

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="Only Linux enforces a limit on the address space."
)


def test_the_test_process_has_a_memory_limit() -> None:
    soft, _ = resource.getrlimit(resource.RLIMIT_AS)

    assert soft != resource.RLIM_INFINITY
    assert soft <= MEMORY_LIMIT_BYTES


def test_an_allocation_over_the_memory_limit_fails_at_once() -> None:
    # Without the limit, the allocation below would take 2 GiB, so the limit is checked first.
    soft, _ = resource.getrlimit(resource.RLIMIT_AS)
    assert soft != resource.RLIM_INFINITY
    assert soft <= MEMORY_LIMIT_BYTES

    with pytest.raises(MemoryError):
        bytearray(MEMORY_LIMIT_BYTES)
