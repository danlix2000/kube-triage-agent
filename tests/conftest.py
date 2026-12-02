"""Settings that apply to the whole test suite."""

import resource
import sys

# The suite peaks at about 0.7 GiB of address space and 0.3 GiB of resident memory. With
# this limit, a test that allocates without bound fails with MemoryError instead of filling
# the memory of the machine, where the kernel would then kill other processes, such as the
# containers of a kind cluster.
MEMORY_LIMIT_BYTES = 2 * 1024**3


def pytest_configure() -> None:
    """Limit the address space of the test process on Linux.

    macOS does not enforce a limit on the address space, so the suite runs there without one.
    A lower limit that is already in place stays.
    """
    if sys.platform != "linux":
        return
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    current = [limit for limit in (soft, hard) if limit != resource.RLIM_INFINITY]
    resource.setrlimit(resource.RLIMIT_AS, (min([MEMORY_LIMIT_BYTES, *current]), hard))
