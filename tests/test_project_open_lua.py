"""project_open's new_tab option: opens beside the current project, never over it.

These run the real handler under lupa with a stubbed `reaper` holding a list
of project tabs.
"""

from pathlib import Path

import pytest

LUA_SRC = (
    Path(__file__).resolve().parent.parent
    / "reaper_scripts"
    / "reaper_mcp_server.lua"
)

WORK = "C:\\Songs\\Work.rpp"
OTHER = "C:\\Songs\\Other.rpp"


@pytest.fixture
def bridge():
    lupa = pytest.importorskip("lupa")
    source = LUA_SRC.read_text(encoding="utf-8")
    start = source.index("function project.project_open(p)")
    end = source.index("\nend\n", start)
    runtime = lupa.LuaRuntime()
    runtime.execute(
        """
        project = {}
        tabs, current, os_name, tab_fails = {}, 1, "Win64", false
        function add_tab(path) tabs[#tabs + 1] = {path = path} end
        reaper = {
          GetOS = function() return os_name end,
          file_exists = function(path) return path:find("missing") == nil end,
          EnumProjects = function(i)
            local t = tabs[i == -1 and current or i + 1]
            if t then return t, t.path end
          end,
          SelectProjectInstance = function(t)
            for i, v in ipairs(tabs) do if v == t then current = i end end
          end,
          Main_OnCommand = function(id)
            assert(id == 41929, "unexpected action " .. id)
            if tab_fails then return end
            add_tab("")
            current = #tabs
          end,
          Main_openProject = function(path) tabs[current].path = path end,
          GetProjectName = function() return true, tabs[current].path end,
          CountTracks = function() return 0 end,
          CountMediaItems = function() return 0 end,
          Master_GetTempo = function() return 120 end,
          GetProjectLength = function() return 0 end,
        }
        """
    )
    runtime.execute(source[start:end] + "\nend\n")
    runtime.globals().add_tab(WORK)
    handler = runtime.eval("project.project_open")

    def call(**params):
        return handler(runtime.table_from(params))

    call.lua = runtime.globals()
    call.paths = lambda: [t.path for t in runtime.globals().tabs.values()]
    return call


def test_default_replaces_the_current_tab(bridge):
    result = bridge(path=OTHER)
    assert bridge.paths() == [OTHER]
    assert result["already_open"] is False


def test_new_tab_keeps_the_current_project(bridge):
    result = bridge(path=OTHER, new_tab=True)
    assert bridge.paths() == [WORK, OTHER]
    assert bridge.lua.current == 2
    assert result["already_open"] is False


def test_new_tab_switches_to_a_project_that_is_already_open(bridge):
    bridge.lua.add_tab(OTHER)
    result = bridge(path=OTHER.lower().replace("\\", "/"), new_tab=True)
    assert bridge.paths() == [WORK, OTHER]
    assert bridge.lua.current == 2
    assert result["already_open"] is True


def test_paths_differing_only_by_case_are_different_files_off_windows(bridge):
    bridge.lua.os_name = "Other"
    bridge.lua.add_tab("/songs/other.rpp")
    bridge(path="/songs/Other.rpp", new_tab=True)
    assert bridge.paths() == [WORK, "/songs/other.rpp", "/songs/Other.rpp"]


def test_missing_file_does_not_leave_an_empty_tab(bridge):
    result, error = bridge(path="C:\\missing.rpp", new_tab=True)
    assert result is None
    assert "not found" in error
    assert bridge.paths() == [WORK]


def test_current_project_survives_when_no_tab_is_created(bridge):
    bridge.lua.tab_fails = True
    result, error = bridge(path=OTHER, new_tab=True)
    assert result is None
    assert "new project tab" in error
    assert bridge.paths() == [WORK]
