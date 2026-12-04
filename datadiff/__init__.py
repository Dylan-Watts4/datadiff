"""datadiff: offline keyed table diff with a reproducible SHA-256 report."""

from datadiff._version import BUILD_DATE, ENGINE_VERSION, REPORT_FORMAT_VERSION

__version__ = ENGINE_VERSION

__all__ = ["BUILD_DATE", "ENGINE_VERSION", "REPORT_FORMAT_VERSION", "__version__"]
