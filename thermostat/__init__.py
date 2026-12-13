"""Thermostat Protocol core simulation (Slice A).

Simulation only.  See ``CONTRACT.md`` for the binding model and
``thermostat.core`` for the implementation and documented PID gains.
"""

from .core import CONTROLLERS, SCENARIOS, simulate

__all__ = ["CONTROLLERS", "SCENARIOS", "simulate"]
