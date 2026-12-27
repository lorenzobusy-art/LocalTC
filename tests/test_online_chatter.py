"""Beside VATSIM or IVAO, ATC talks to the other flights only when the settings ask for it."""

import types

from localtc.atc_core.engine import AtcEngine, EngineConfig
from localtc.config import AtcConfig


def _quiet(**cfg) -> bool:
    return AtcEngine._others_quiet(types.SimpleNamespace(cfg=EngineConfig(**cfg)))


def test_other_flights_are_left_alone_on_a_network_by_default():
    assert AtcConfig().online_chatter is False
    assert _quiet(online_network="vatsim") and _quiet(online_network="ivao")
    assert not _quiet()
    assert not _quiet(online_network="vatsim", online_chatter=True)
