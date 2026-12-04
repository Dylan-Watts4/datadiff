"""Hypothesis runs at least 500 examples, with no per-example deadline."""

from __future__ import annotations

from hypothesis import HealthCheck, settings

settings.register_profile(
    "datadiff",
    max_examples=500,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
settings.load_profile("datadiff")
