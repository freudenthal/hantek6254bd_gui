"""Acquisition: conversion of raw frames to volts, and the simulated device."""

from .decode import Waveform, codes_to_volts, decode, time_axis, volts_to_code
from .interface import ScopeDevice
from .simulated import DEFAULT_SIGNALS, SimulatedScope, constant, sine, square, triangle

__all__ = [
    "DEFAULT_SIGNALS",
    "ScopeDevice",
    "SimulatedScope",
    "Waveform",
    "codes_to_volts",
    "constant",
    "decode",
    "sine",
    "square",
    "time_axis",
    "triangle",
    "volts_to_code",
]
