"""The base for every fault this tool raises about its own work.

`lane.cli` catches this one type, so a fault reaches the caller as a report
rather than as a traceback. The spec promises a report: it says a failed
Dispatch is data, and that a clear message names what stopped the work.

Every module that raises its own exception derives from this. A fault that
does not derive from it escapes the handler, so add new ones here.
"""

from __future__ import annotations


class LaneError(Exception):
    """A fault in the tool's own work, reportable to the caller."""
