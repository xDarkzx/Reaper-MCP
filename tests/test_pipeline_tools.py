"""Tests for reaper_mcp/tools/pipeline_tools.py.

compute_items_extent is a pure function (no REAPER/IPC mocking needed),
extracted so bounce_stems' time-selection range - the render action
renders the time selection - is directly testable.
"""

from reaper_mcp.tools.pipeline_tools import compute_items_extent


def _item(position, length):
    return {"position": position, "length": length}


def test_compute_items_extent_empty_list_returns_none_start():
    min_start, max_end = compute_items_extent([])
    assert min_start is None
    assert max_end == 0.0


def test_compute_items_extent_single_item():
    min_start, max_end = compute_items_extent([_item(2.0, 4.0)])
    assert min_start == 2.0
    assert max_end == 6.0


def test_compute_items_extent_multiple_items_spans_full_range():
    # The render range must span from the earliest item's start to the
    # latest item's end across ALL given tracks, not just one: the action
    # renders the time selection, and a stale or empty one renders the
    # wrong range or nothing.
    items = [
        _item(5.0, 3.0),   # ends at 8.0
        _item(0.0, 2.0),   # starts at 0.0 - the real minimum
        _item(10.0, 1.5),  # ends at 11.5 - the real maximum
    ]
    min_start, max_end = compute_items_extent(items)
    assert min_start == 0.0
    assert max_end == 11.5


def test_compute_items_extent_ignores_item_order():
    forward = [_item(0.0, 1.0), _item(10.0, 1.0)]
    backward = [_item(10.0, 1.0), _item(0.0, 1.0)]
    assert compute_items_extent(forward) == compute_items_extent(backward)


# ---- bounce_stems runs the right action and restores the time selection ----

import asyncio  # noqa: E402
from unittest.mock import patch  # noqa: E402

from mcp.server.fastmcp import FastMCP  # noqa: E402

from reaper_mcp.tools import pipeline_tools  # noqa: E402


class _StemClient:
    """Answers like ReaperClient.execute, with payloads under "data"."""

    def __init__(self, fail_action=False):
        self.calls = []
        self.time = (12.0, 16.0)  # the user's own time selection
        self.fail_action = fail_action

    async def execute(self, command, **kw):
        self.calls.append((command, kw))
        if command == "item_get_all":
            return {"success": True, "data": {"items": [{"position": 1.0, "length": 4.0}]}}
        if command == "selection_get_time":
            s, e = self.time
            return {"success": True, "data": {"start": s, "end": e, "length": e - s}}
        if command == "selection_set_time":
            self.time = (kw["start"], kw["end"])
        if command == "project_main_action" and self.fail_action:
            raise RuntimeError("action failed")
        return {"success": True, "data": {}}


def _bounce(client):
    mcp = FastMCP("t")
    with patch("reaper_mcp.main.client", client):
        pipeline_tools.register(mcp)
    return asyncio.run(mcp._tool_manager._tools["bounce_stems"].fn(track_indices="[0, 2]"))


def test_bounce_stems_runs_the_stereo_selected_area_action():
    # Issue #51: it ran 40892, the multichannel post-fader variant, which
    # ignores the time selection the tool had just set.
    client = _StemClient()
    _bounce(client)
    actions = [kw["command_id"] for c, kw in client.calls if c == "project_main_action"]
    assert actions == [pipeline_tools.RENDER_STEREO_STEMS_ACTION] == [41719]


def test_bounce_stems_renders_the_items_span_then_restores_the_users_selection():
    client = _StemClient()
    _bounce(client)
    sets = [(kw["start"], kw["end"]) for c, kw in client.calls if c == "selection_set_time"]
    assert sets == [(1.0, 5.0), (12.0, 16.0)]
    assert client.time == (12.0, 16.0)


def test_bounce_stems_restores_the_selection_even_if_the_render_fails():
    client = _StemClient(fail_action=True)
    try:
        _bounce(client)
    except RuntimeError:
        pass
    assert client.time == (12.0, 16.0)
