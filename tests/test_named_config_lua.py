"""apply_named_config writes plugin named-config values and trusts only the read-back.

Issue #44: ReaEQ's high-pass band ships disabled and its enable state isn't
an automatable param. TrackFX_SetNamedConfigParm returned false for
BANDENABLED4 even though the write took effect (confirmed by read-back and
audio), so success must come from TrackFX_GetNamedConfigParm.
"""

from pathlib import Path

import pytest

LUA_SRC = Path(__file__).resolve().parent.parent / "reaper_scripts" / "reaper_mcp_server.lua"


def _apply(stub: str):
    lupa = pytest.importorskip("lupa")
    source = LUA_SRC.read_text(encoding="utf-8")
    start = source.index("local function sorted_name_pairs")
    end = source.index("local function build_fx_chain")
    rt = lupa.LuaRuntime()
    rt.execute(stub)
    fn = rt.execute(source[start:end] + "\nreturn apply_named_config\n")
    return rt, fn


STORE_STUB = """
store = {}
reaper = {
  TrackFX_SetNamedConfigParm = function(tr, fx, key, val) store[key] = val; return false end,
  TrackFX_GetNamedConfigParm = function(tr, fx, key) return store[key] ~= nil, store[key] or "" end,
}
"""


def test_write_reported_ok_from_readback_even_when_setter_returns_false():
    rt, apply = _apply(STORE_STUB)
    results = apply("TR", 0, rt.table_from({"BANDENABLED4": "1"}))
    r = results[1]
    assert r["key"] == "BANDENABLED4"
    assert r["value"] == "1"
    assert r["ok"] is True
    assert rt.eval("store.BANDENABLED4") == "1"


def test_write_that_does_not_stick_is_reported_not_ok():
    stub = """
    reaper = {
      TrackFX_SetNamedConfigParm = function() return true end,
      TrackFX_GetNamedConfigParm = function() return true, "0" end,
    }
    """
    rt, apply = _apply(stub)
    results = apply("TR", 0, rt.table_from({"BANDENABLED4": "1"}))
    assert results[1]["ok"] is False
    assert results[1]["value"] == "0"


def test_missing_api_reports_error_instead_of_crashing():
    rt, apply = _apply("reaper = {}")
    results = apply("TR", 0, rt.table_from({"BANDENABLED4": "1"}))
    assert "6.37" in results[1]["error"]


def test_no_named_config_is_a_no_op():
    rt, apply = _apply(STORE_STUB)
    results = apply("TR", 0, None)
    assert len(results) == 0


# REAPER stores a number however the plugin formats it: ReaEQ reads 1.0 back
# as "1". Issue #51: that was reported ok=false although the write took.
NUMBER_STUB = """
store = {}
reaper = {
  TrackFX_SetNamedConfigParm = function(tr, fx, key, val)
    store[key] = tostring(math.floor(tonumber(val)))
    return true
  end,
  TrackFX_GetNamedConfigParm = function(tr, fx, key) return store[key] ~= nil, store[key] or "" end,
}
"""


def test_a_number_that_reads_back_reformatted_is_ok():
    rt, apply = _apply(NUMBER_STUB)
    r = apply("TR", 0, rt.table_from({"BANDENABLED4": 1.0}))[1]
    assert (r["requested"], r["value"], r["ok"]) == ("1.0", "1", True)


def test_a_number_that_reads_back_different_is_not_ok():
    rt, apply = _apply(NUMBER_STUB)
    assert apply("TR", 0, rt.table_from({"BANDTYPE4": 4.7}))[1]["ok"] is False


def test_strings_still_compare_exactly():
    rt, apply = _apply(NUMBER_STUB)
    assert apply("TR", 0, rt.table_from({"BANDTYPE4": "4.0"}))[1]["ok"] is False


# ---- setup_effect_bus / setup_master_chain share setup_fx_chain's entry code ----

FX_STUB = """
compose = {}
config = {}
renamed = {}
params = {}
function json_decode(s) return nil end
function vol_from_db(db) return 10 ^ (db / 20) end
function native_color_from_array(c) return 0 end
function clamp(v, lo, hi) return math.max(lo, math.min(hi, v)) end
reaper = {
  Undo_BeginBlock = function() end, Undo_EndBlock = function() end,
  PreventUIRefresh = function() end, UpdateArrange = function() end,
  CountTracks = function() return 2 end,
  InsertTrackAtIndex = function() end,
  GetTrack = function(proj, i) return "BUS" end,
  GetMasterTrack = function() return "MASTER" end,
  GetSetMediaTrackInfo_String = function() end,
  SetMediaTrackInfo_Value = function() end,
  TrackFX_GetCount = function() return 0 end,
  TrackFX_AddByName = function() return 0 end,
  TrackFX_GetNumParams = function() return 20 end,
  TrackFX_GetParamName = function(tr, fx, pi) return true, "P" .. pi end,
  TrackFX_SetParam = function(tr, fx, pi, v) params[pi] = v end,
  TrackFX_GetParam = function(tr, fx, pi) return params[pi] or 0 end,
  TrackFX_FormatParamValue = function(tr, fx, pi, v) return true, tostring(v) end,
  TrackFX_SetNamedConfigParm = function(tr, fx, key, val)
    if key == "renamed_name" then renamed[tr] = val else config[key] = val end
    return false
  end,
  TrackFX_GetNamedConfigParm = function(tr, fx, key) return true, config[key] or "" end,
}
"""

ENTRY = {
    "name": "ReaEQ",
    "params_by_index": {"14": 0.5, "99": 0.1},
    "named_config": {"BANDENABLED4": "1", "BANDTYPE4": "4"},
    "renamed_name": "[MIX] ReaEQ",
}


def _fx_runtime(handler):
    lupa = pytest.importorskip("lupa")
    source = LUA_SRC.read_text(encoding="utf-8")
    helpers = source[source.index("local function sorted_index_pairs"):source.index("local function build_fx_chain")]
    start = source.index(f"function compose.{handler}(p)")
    end = source.index("\nend\n", start)
    rt = lupa.LuaRuntime()
    rt.execute(FX_STUB)
    rt.execute(helpers + source[start:end] + "\nend\n")
    return rt


def test_effect_bus_applies_named_config_rename_and_reports_them():
    rt = _fx_runtime("setup_effect_bus")
    result = rt.eval("compose.setup_effect_bus")(rt.table_from({
        "bus_name": "MIX: Plate",
        "fx_chain": rt.table_from([_lua_entry(rt)]),
    }))
    fx = result["fx_added"][1]
    assert rt.eval("config.BANDENABLED4") == "1"
    assert rt.eval("renamed.BUS") == "[MIX] ReaEQ"
    assert all(r["ok"] for r in fx["named_config_set"].values())
    errors = [p["error"] for p in fx["params_set"].values() if p["error"]]
    assert errors == ["Invalid parameter index"]  # index 99 of 20, reported not dropped


def test_master_chain_applies_named_config_rename_and_reports_them():
    rt = _fx_runtime("setup_master_chain")
    result = rt.eval("compose.setup_master_chain")(rt.table_from({
        "fx_chain": rt.table_from([_lua_entry(rt)]),
    }))
    fx = result["fx_added"][1]
    assert rt.eval("renamed.MASTER") == "[MIX] ReaEQ"
    assert all(r["ok"] for r in fx["named_config_set"].values())
    assert fx["params_set"][1]["index"] == 14


def _lua_entry(rt):
    return rt.table_from({
        "name": ENTRY["name"],
        "params_by_index": rt.table_from(ENTRY["params_by_index"]),
        "named_config": rt.table_from(ENTRY["named_config"]),
        "renamed_name": ENTRY["renamed_name"],
    })
