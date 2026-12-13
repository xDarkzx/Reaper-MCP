"""get_track_instruments' engine_instrument label: shown at all, and only
for tracks that really are orchestral instruments."""

import asyncio
from unittest.mock import patch

import pytest
from mcp.server.fastmcp import FastMCP

from reaper_mcp.tools import compose_tools
from reaper_mcp.tools.compose_helpers import _build_live_track_map, _orchestral_instrument


@pytest.mark.parametrize("name, label", [
    ("Violins 1", "violin_1"), ("Vln1", "violin_1"), ("Celli", "cello"),
    ("French Horn", "french_horn"), ("Horns", "french_horn"),
    ("Bass Trombone", "trombone"), ("Bassoon", "bassoon"), ("Upright Bass", "bass"),
    ("Bass", "bass"), ("Choir", "choir"), ("Choirs", "choir"), ("Pianos", "piano"),
    ("Timpani", "timpani"),
])
def test_orchestral_names_get_their_label(name, label):
    assert _orchestral_instrument(name) == label


@pytest.mark.parametrize("name", [
    # band / electronic parts that named an orchestral word
    "Lead Vocal", "Backing Vocals", "Vocals", "Bass Guitar", "Synth Bass", "Sub Bass",
    "808 Bass", "Perc Loop", "Lead Vox",
    # short keywords found inside other words
    "Chords", "John Vox", "Clap", "Flanger Pad", "Obscure FX",
    # no instrument named
    "Kick", "Strings", "VSTi: ReaSynth (Cockos)",
])
def test_other_tracks_get_no_label(name):
    assert _orchestral_instrument(name) is None


def test_the_vsti_name_counts_too():
    tracks = [{"track_index": 0, "name": "Track 1", "instrument": "VSTi: Harp Library (Vendor)"},
              {"track_index": 1, "name": "Lead Vocal", "instrument": None}]
    assert _build_live_track_map(tracks) == {"0": "harp"}


class _Client:
    async def execute(self, command, **kw):
        assert command == "get_track_instruments"
        return {"success": True, "id": "x", "data": {"track_count": 3, "tracks": [
            {"track_index": 0, "name": "Violins 1", "instrument": "VSTi: Strings (Vendor)", "item_count": 1},
            {"track_index": 1, "name": "Lead Vocal", "instrument": None, "item_count": 1},
            {"track_index": 2, "name": "Bass Guitar", "instrument": None, "item_count": 1},
        ]}}


def test_the_tool_reads_the_tracks_inside_the_response():
    # It looked for "tracks" at the top of {success, data, id}, so the label
    # was never added.
    mcp = FastMCP("t")
    with patch("reaper_mcp.main.client", _Client()):
        compose_tools.register(mcp)
    result = asyncio.run(mcp._tool_manager._tools["get_track_instruments"].fn())
    labels = {t["name"]: t.get("engine_instrument") for t in result["data"]["tracks"]}
    assert labels == {"Violins 1": "violin_1", "Lead Vocal": None, "Bass Guitar": None}
