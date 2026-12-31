"""The mix engine leaves the user's own FX and tracks alone.

Found while verifying issue #44 on a real project:
- engine_master / engine_mix with clean=True fell back to deleting FX by
  name (Pro-Q 3, Pro-C 2, Pro-L, ReaEQ...) whenever no "[MIX] "-tagged FX
  were present, which would wipe a hand-built FabFilter master chain.
- engine_fix_mix added untagged FX, so it depended on that fallback.
- A reverb return named "Plate Reverb (Vocals)" got lead-vocal EQ/comp, and
  plain "Guitar"/"Bass" tracks matched no role in the rock styles.
"""

import json
from pathlib import Path

import pytest

import reaper_mcp.mix_engine.catalog  # noqa: F401  (registers styles)
from reaper_mcp.mix_engine import _MIX_FX_PREFIX
from reaper_mcp.mix_engine.profiles_v2 import get_profile, is_bus_track, resolve_roles

LUA_SRC = Path(__file__).resolve().parent.parent / "reaper_scripts" / "reaper_mcp_server.lua"

DEMO_TRACKS = [
    {"index": i, "name": n, "item_count": items, "receive_count": recv}
    for i, (n, items, recv) in enumerate([
        ("Guitar", 1, 0), ("Bass", 1, 0), ("Drums", 1, 0), ("Vocals", 1, 0),
        ("Piano", 1, 0), ("Other", 1, 0), ("Plate Reverb (Vocals)", 0, 1),
    ])
]


# ---- cleanup goes by ownership record, never by name (#51) -------------------
# These run the real Lua (engine_cleanup, apply_fx_entry, configure_tracks)
# against a stub project: tracks with FX (GUID + display name), the per-track
# extension state the records live in, media items, and deletion.

PROJECT_STUB = """
compose = {}
function json_decode(s) if type(s) == "table" then return s end return nil end
function vol_from_db(db) return 10 ^ (db / 20) end
function clamp(v, lo, hi) return math.max(lo, math.min(hi, v)) end
function build_track_info(tr, ti) return {index = ti} end
function native_color_from_array(c) return 0 end
MASTER_TRACK_INDEX = -1
guid_seq = 0
function new_track(name, items, ext)
  return {name = name, fx = {}, items = items or 0, ext = ext or {}}
end
function add_fx(tr, name)
  guid_seq = guid_seq + 1
  local fx = {name = name, guid = string.format("{%08d-0000-0000-0000-000000000000}", guid_seq)}
  tr.fx[#tr.fx+1] = fx
  return fx
end
tracks = {}
master = new_track("MASTER")
function batch_track_from_index(ti)
  if ti == -1 then return master end
  return tracks[ti + 1]
end
reaper = {
  Undo_BeginBlock = function() end, Undo_EndBlock = function() end,
  PreventUIRefresh = function() end, UpdateArrange = function() end,
  CountTracks = function() return #tracks end,
  GetTrack = function(proj, i) return tracks[i + 1] end,
  GetMasterTrack = function() return master end,
  InsertTrackAtIndex = function(i) table.insert(tracks, i + 1, new_track("")) end,
  DeleteTrack = function(tr)
    for i, t in ipairs(tracks) do if t == tr then table.remove(tracks, i); return end end
  end,
  CountTrackMediaItems = function(tr) return tr.items end,
  GetTrackName = function(tr) return true, tr.name end,
  ShowConsoleMsg = function() end,
  GetSetMediaTrackInfo_String = function(tr, key, val, set)
    if key == "P_NAME" then
      if set then tr.name = val end
      return true, tr.name
    end
    if set then tr.ext[key] = val; return true, val end
    return tr.ext[key] ~= nil, tr.ext[key] or ""
  end,
  SetMediaTrackInfo_Value = function() end,
  TrackFX_GetCount = function(tr) return #tr.fx end,
  TrackFX_GetFXGUID = function(tr, fi) return tr.fx[fi + 1].guid end,
  TrackFX_GetFXName = function(tr, fi) return true, tr.fx[fi + 1].name end,
  TrackFX_Delete = function(tr, fi) table.remove(tr.fx, fi + 1) end,
  TrackFX_AddByName = function(tr, name) add_fx(tr, name); return #tr.fx - 1 end,
  TrackFX_SetNamedConfigParm = function(tr, fi, key, val)
    if key == "renamed_name" then tr.fx[fi + 1].name = val end
    return true
  end,
  TrackFX_GetNamedConfigParm = function() return true, "" end,
}
"""

LEGACY = ["[MIX] ReaEQ", "[MIX] ReaComp", "[MIX] ReaVerbate", "[MIX] ReaLimit"]


def _project(lupa_setup: str):
    lupa = pytest.importorskip("lupa")
    source = LUA_SRC.read_text(encoding="utf-8")
    helpers = source[source.index("local function sorted_index_pairs"):source.index("local function build_fx_chain")]
    rt = lupa.LuaRuntime()
    rt.execute(PROJECT_STUB)
    chunks = [helpers]
    for sig in ("function compose.setup_fx_chain(p)", "function compose.configure_tracks(p)"):
        start = source.index(sig)
        chunks.append(source[start:source.index("\nend\n", start)] + "\nend\n")
    start = source.index("local function decode_list(v)")
    chunks.append(source[start:source.index("\nend\n", source.index("function compose.engine_cleanup(p)"))] + "\nend\n")
    # One chunk: the helpers are `local` and must stay visible to the handlers.
    rt.execute("\n".join(chunks))
    rt.execute(lupa_setup)
    return rt


def _cleanup(rt, owners, track_indices, buses=False, legacy=LEGACY):
    result = rt.eval("compose.engine_cleanup")(rt.table_from({
        "owners": rt.table_from(owners),
        "track_indices": rt.table_from(track_indices),
        "buses": buses,
        "legacy_names": rt.table_from(legacy),
        "legacy_bus_prefix": "MIX:",
    }))
    return result


def _fx_names(rt, lua_track):
    return [fx["name"] for fx in rt.eval(f"{lua_track}.fx").values()]


def _track_names(rt):
    return [t["name"] for t in rt.eval("tracks").values()]


def _add_owned(rt, track_index, name, owner):
    """Add an FX the way the engines do: through setup_fx_chain with an owner."""
    rt.eval("compose.setup_fx_chain")(rt.table_from({"tracks": rt.table_from([rt.table_from({
        "track_index": track_index,
        "fx_chain": rt.table_from([rt.table_from({
            "name": name, "renamed_name": f"[MIX] {name}", "owner": owner})]),
    })])}))


def test_owned_fx_go_and_a_user_fx_named_like_the_engines_stays():
    # Issue #51: a user FX named "[MIX] My own EQ" was deleted by clean=True.
    rt = _project('tracks[1] = new_track("Bass", 1)')
    _add_owned(rt, 0, "ReaEQ", "mix")
    rt.execute('add_fx(tracks[1], "[MIX] My own EQ"); add_fx(tracks[1], "[MIX] ReaEQ")')
    _cleanup(rt, ["mix"], [0])
    # The track has a record, so the old-name rule is off: only the owned FX went.
    assert _fx_names(rt, "tracks[1]") == ["[MIX] My own EQ", "[MIX] ReaEQ"]


def test_another_engines_fx_stay():
    rt = _project('tracks[1] = new_track("Vox", 1)')
    _add_owned(rt, 0, "ReaEQ", "mix")
    _add_owned(rt, 0, "ReaComp", "fix_mix")
    _cleanup(rt, ["fix_mix"], [0])
    assert _fx_names(rt, "tracks[1]") == ["[MIX] ReaEQ"]


def test_a_track_mixed_before_records_existed_is_cleaned_by_the_old_names():
    rt = _project("""
    tracks[1] = new_track("Bass", 1)
    add_fx(tracks[1], "VST: ReaEQ (Cockos)")
    add_fx(tracks[1], "[MIX] ReaEQ")
    add_fx(tracks[1], "[MIX] My own EQ")
    add_fx(tracks[1], "[MIX] ReaComp")
    """)
    result = _cleanup(rt, ["mix"], [0])
    assert _fx_names(rt, "tracks[1]") == ["VST: ReaEQ (Cockos)", "[MIX] My own EQ"]
    assert {r["owner"] for r in result["fx_removed"].values()} == {"legacy"}


def test_records_of_fx_the_user_deleted_are_dropped():
    rt = _project('tracks[1] = new_track("Bass", 1)')
    _add_owned(rt, 0, "ReaEQ", "mix")
    _add_owned(rt, 0, "ReaComp", "fix_mix")
    rt.execute("table.remove(tracks[1].fx, 1)")  # the user deletes the mix EQ
    _cleanup(rt, ["master"], [0])
    record = rt.eval('tracks[1].ext["P_EXT:reapermcp_owned_fx"]')
    assert record.count("=") == 1 and record.startswith("fix_mix=")


def test_the_master_is_cleaned_by_record_and_keeps_the_users_chain():
    rt = _project('add_fx(master, "VST3: FabFilter Pro-L 2 (FabFilter)")')
    rt.eval("compose.setup_fx_chain")(rt.table_from({"tracks": rt.table_from([rt.table_from({
        "track_index": -1,
        "fx_chain": rt.table_from([rt.table_from({"name": "ReaLimit", "renamed_name": "[MIX] ReaLimit",
                                                  "owner": "master"})]),
    })])}))
    _cleanup(rt, ["master", "fix_mix"], [-1])
    assert _fx_names(rt, "master") == ["VST3: FabFilter Pro-L 2 (FabFilter)"]


def test_buses_go_by_owner_tag_and_old_ones_only_when_clearly_the_engines():
    rt = _project("""
    tracks[1] = new_track("Kick", 1)
    tracks[2] = new_track("MIX: Hall", 0, {["P_EXT:reapermcp_owner"] = "mix"})
    tracks[3] = new_track("MIX: Room", 0)            -- older engine bus
    add_fx(tracks[3], "[MIX] ReaVerbate")
    tracks[4] = new_track("MIX: my stems", 3)         -- user track with audio
    tracks[5] = new_track("MIX: Plate", 0)            -- older bus the user added FX to
    add_fx(tracks[5], "[MIX] ReaVerbate"); add_fx(tracks[5], "VST: ReaDelay (Cockos)")
    tracks[6] = new_track("BUS: Vocal Plate", 0, {["P_EXT:reapermcp_owner"] = "vocal_chain"})
    """)
    result = _cleanup(rt, ["mix"], [], buses=True)
    assert _track_names(rt) == ["Kick", "MIX: my stems", "MIX: Plate", "BUS: Vocal Plate"]
    kept = {k["name"]: k["reason"] for k in result["kept_buses"].values()}
    assert kept == {"MIX: my stems": "has media items",
                    "MIX: Plate": "has FX the engine didn't add: VST: ReaDelay (Cockos)"}


def test_configure_tracks_refuses_a_missing_track_when_asked_not_to_create():
    # Issue #51: a stale index made configure_tracks create empty tracks and
    # put the mix on them.
    rt = _project('tracks[1] = new_track("Kick", 1)')
    fn = rt.eval("""function(p)
      local r, err = compose.configure_tracks(p)
      return r, err
    end""")
    result, err = fn(rt.table_from({
        "tracks": rt.table_from([rt.table_from({"track_index": 3, "volume_db": -4})]),
        "create_missing": False,
    }))
    assert result is None and "Track not found: 3" in err
    assert _track_names(rt) == ["Kick"]


def test_configure_tracks_still_creates_tracks_for_direct_callers():
    rt = _project('tracks[1] = new_track("Kick", 1)')
    rt.eval("compose.configure_tracks")(rt.table_from({
        "tracks": rt.table_from([rt.table_from({"track_index": 2, "name": "Pad"})]),
    }))
    assert len(_track_names(rt)) == 3


# ---- role resolution ---------------------------------------------------------

def test_plain_guitar_and_bass_resolve_in_rock():
    roles = resolve_roles(get_profile("alt_rock"), DEMO_TRACKS)
    assert roles[0] == "rhythm_guitar"
    assert roles[1] == "bass_guitar"


def test_reverb_return_is_not_given_an_instrument_role():
    assert is_bus_track(DEMO_TRACKS[6])
    assert 6 not in resolve_roles(get_profile("alt_rock"), DEMO_TRACKS)


def test_generic_name_never_lands_on_a_role_the_style_lacks():
    # swing_jazz has no guitar role and no full-kit drums role.
    roles = resolve_roles(get_profile("swing_jazz"), DEMO_TRACKS)
    assert 0 not in roles and 2 not in roles
    assert roles[1] == "upright_bass"


def test_style_alias_still_beats_generic_name():
    tracks = [{"index": 0, "name": "Lead Gtr", "item_count": 1, "receive_count": 0}]
    assert resolve_roles(get_profile("alt_rock"), tracks)[0] == "lead_guitar"


def test_track_without_counts_is_not_treated_as_bus():
    assert not is_bus_track({"index": 0, "name": "Vocals"})


# ---- fix_mix tags its FX and skips returns ----------------------------------

class _FixMixClient:
    def __init__(self):
        self.calls = {}

    async def execute(self, command, **params):
        self.calls.setdefault(command, []).append(params)
        if command == "track_get_all":
            return {"data": {"tracks": DEMO_TRACKS}}
        return {"data": {}}


@pytest.mark.asyncio
async def test_fix_mix_tags_fx_and_skips_reverb_return(monkeypatch):
    from reaper_mcp.mix_engine import fix_mix
    from reaper_mcp.mix_engine.detect import PluginSuite
    from reaper_mcp.mix_engine.selection import PluginSelection

    async def stock(_client):
        return PluginSelection.uniform(PluginSuite.REAPER_STOCK)

    monkeypatch.setattr(fix_mix, "select_plugins", stock)
    client = _FixMixClient()
    await fix_mix.run_fix_mix(client, style="alt_rock")

    tracks = json.loads(client.calls["setup_fx_chain"][0]["tracks"])
    assert 6 not in [t["track_index"] for t in tracks]
    assert all(fx["renamed_name"].startswith(_MIX_FX_PREFIX)
               for t in tracks for fx in t["fx_chain"])
    master = json.loads(client.calls["setup_master_chain"][0]["fx_chain"])
    assert master and all(fx["renamed_name"].startswith(_MIX_FX_PREFIX) for fx in master)


# ---- issue #51 repro: a re-run after new tracks must not hit phantom tracks ----

class _ProjectClient:
    """A project the engine changes: cleanup deletes the old buses (shifting
    the tracks below them), setup_effect_bus appends one, configure_tracks
    refuses indices past the end when create_missing=False."""

    def __init__(self, tracks):
        self.tracks = [dict(t) for t in tracks]
        self.configured = []
        self.fx_tracks = []

    def _listing(self):
        return [{**t, "index": i} for i, t in enumerate(self.tracks)]

    async def execute(self, command, **p):
        if command == "track_get_all":
            return {"data": {"tracks": self._listing()}}
        if command == "engine_cleanup":
            gone = [t["name"] for t in self.tracks if t.get("owner") in json.loads(p["owners"])]
            self.tracks = [t for t in self.tracks if t["name"] not in gone]
            return {"data": {"fx_removed": [], "buses_removed": [{"name": n} for n in gone],
                             "kept_buses": []}}
        if command == "track_delete_batch":  # how cleanup deleted buses before #51
            doomed = set(json.loads(p["entries"])[0]["track_indices"])
            self.tracks = [t for i, t in enumerate(self.tracks) if i not in doomed]
            return {"data": {}}
        if command == "configure_tracks":
            for e in json.loads(p["tracks"]):
                if e["track_index"] >= len(self.tracks):
                    assert p.get("create_missing") is False
                    raise RuntimeError(f"Track not found: {e['track_index']}")
                self.configured.append(self.tracks[e["track_index"]]["name"])
            return {"data": {}}
        if command == "setup_fx_chain":
            summary = []
            for e in json.loads(p["tracks"]):
                self.fx_tracks.append(self.tracks[e["track_index"]]["name"])
                summary.append({"track_index": e["track_index"], "fx_added": [
                    {"name": fx["name"], "fx_index": 0, "params_set": [], "named_config_set": []}
                    for fx in e["fx_chain"]]})
            return {"data": {"summary": summary}}
        if command == "setup_effect_bus":
            self.tracks.append({"name": p["bus_name"], "item_count": 0, "receive_count": 1,
                                "owner": p.get("owner")})
            return {"data": {"bus_track_index": len(self.tracks) - 1, "fx_added": []}}
        return {"data": {}}


@pytest.mark.asyncio
async def test_rerun_after_adding_a_track_mixes_the_real_tracks(monkeypatch):
    import reaper_mcp.mix_engine as engine
    from reaper_mcp.mix_engine.detect import PluginSuite
    from reaper_mcp.mix_engine.selection import PluginSelection

    async def stock(_client):
        return PluginSelection.uniform(PluginSuite.REAPER_STOCK)

    monkeypatch.setattr(engine, "select_plugins", stock)
    client = _ProjectClient([{"name": "Vocals", "item_count": 1, "receive_count": 0}])

    first = await engine.run_mix_pipeline(client, {}, "classic_rock", clean=True)
    assert first["success"]
    # The user adds a track after the engine's buses, as track_create does.
    client.tracks.append({"name": "bass guitar real", "item_count": 1, "receive_count": 0})
    client.configured.clear()
    client.fx_tracks.clear()

    second = await engine.run_mix_pipeline(client, {}, "classic_rock", clean=True)

    names = [t["name"] for t in client.tracks]
    assert names[:2] == ["Vocals", "bass guitar real"]  # no phantom tracks before the buses
    assert set(second["role_map"].values()) == {"vocal_lead", "bass_guitar"}
    assert second["role_map"][1] == "bass_guitar"
    assert "bass guitar real" in client.configured and "bass guitar real" in client.fx_tracks
    assert second["warnings"] == []


# ---- engine_fix_mix and engine_master clean by ownership (#51) --------------

@pytest.mark.asyncio
async def test_fix_mix_replaces_only_its_own_eq_and_the_engines_master(monkeypatch):
    # It used to append another EQ on every run and clear every "[MIX] "
    # master FX with no clean flag.
    from reaper_mcp.mix_engine import fix_mix
    from reaper_mcp.mix_engine.detect import PluginSuite
    from reaper_mcp.mix_engine.selection import PluginSelection

    async def stock(_client):
        return PluginSelection.uniform(PluginSuite.REAPER_STOCK)

    monkeypatch.setattr(fix_mix, "select_plugins", stock)
    client = _FixMixClient()
    await fix_mix.run_fix_mix(client, style="alt_rock")

    cleanups = client.calls["engine_cleanup"]
    tracks_clean, master_clean = cleanups
    assert json.loads(tracks_clean["owners"]) == ["fix_mix"]
    # Old display names can't tell engine_mix's EQ from this one: off here.
    assert json.loads(tracks_clean["legacy_names"]) == []
    assert 6 not in json.loads(tracks_clean["track_indices"])  # the reverb return
    assert json.loads(master_clean["owners"]) == ["master", "fix_mix"]
    assert json.loads(master_clean["track_indices"]) == [-1]
    entries = json.loads(client.calls["setup_fx_chain"][0]["tracks"])
    assert {fx["owner"] for t in entries for fx in t["fx_chain"]} == {"fix_mix"}
    assert "clean" not in client.calls["setup_master_chain"][0]


@pytest.mark.asyncio
async def test_fix_mix_without_clean_removes_nothing(monkeypatch):
    from reaper_mcp.mix_engine import fix_mix
    from reaper_mcp.mix_engine.detect import PluginSuite
    from reaper_mcp.mix_engine.selection import PluginSelection

    async def stock(_client):
        return PluginSelection.uniform(PluginSuite.REAPER_STOCK)

    monkeypatch.setattr(fix_mix, "select_plugins", stock)
    client = _FixMixClient()
    await fix_mix.run_fix_mix(client, style="alt_rock", clean=False)
    assert "engine_cleanup" not in client.calls


class _MasterClient:
    def __init__(self, fx_added):
        self.calls = {}
        self.fx_added = fx_added

    async def execute(self, command, **params):
        self.calls.setdefault(command, []).append(params)
        if command == "setup_master_chain":
            return {"data": {"fx_added": self.fx_added}}
        return {"data": {}}


@pytest.mark.asyncio
async def test_engine_master_cleans_by_owner_and_reports_what_failed(monkeypatch):
    from reaper_mcp.mix_engine import master
    from reaper_mcp.mix_engine.detect import PluginSuite
    from reaper_mcp.mix_engine.selection import PluginSelection

    async def stock(_client):
        return PluginSelection.uniform(PluginSuite.REAPER_STOCK)

    monkeypatch.setattr(master, "select_plugins", stock)
    client = _MasterClient([
        {"name": "ReaEQ", "fx_index": 0, "params_set": [],
         "named_config_set": [{"key": "BANDENABLED4", "requested": "1", "value": "0", "ok": False}]},
        {"name": "ReaLimit", "error": "Plugin not installed or name mismatch"},
    ])
    result = await master.run_master_pipeline(client, "alt_rock", clean=True)

    cleanup = client.calls["engine_cleanup"][0]
    assert json.loads(cleanup["owners"]) == ["master", "fix_mix"]
    assert json.loads(cleanup["track_indices"]) == [-1]
    assert result["success"] is False  # a stage of the chain is missing
    assert result["warnings"] == [
        "master: ReaEQ: BANDENABLED4 asked for '1', reads back '0'",
        "master: ReaLimit: Plugin not installed or name mismatch",
    ]
