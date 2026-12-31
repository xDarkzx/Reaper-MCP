"""The engines report what the bridge says happened, not what they sent (#51)."""

from reaper_mcp.mix_engine.results import fx_chain_warnings, fx_list_warnings


def _response(summary):
    return {"success": True, "id": "x", "data": {"summary": summary}}


def test_clean_tracks_count_as_applied_with_no_warnings():
    applied, warnings = fx_chain_warnings(_response([
        {"track_index": 0, "track_name": "Kick", "fx_added": [
            {"name": "ReaEQ", "fx_index": 0, "params_set": [{"index": 1, "value": 0.5}],
             "named_config_set": [{"key": "BANDENABLED4", "requested": "1", "value": "1", "ok": True}]}]},
    ]))
    assert applied == {0}
    assert warnings == []


def test_a_missing_track_or_plugin_is_not_counted_and_is_reported():
    applied, warnings = fx_chain_warnings(_response([
        {"track_index": 9, "error": "Track not found: 9"},
        {"track_index": 1, "track_name": "Bass", "fx_added": [{"name": "Pro-Q 3", "error": "FX not found"}]},
    ]))
    assert applied == set()
    assert warnings == ["track 9: Track not found: 9", "track 1 (Bass): Pro-Q 3: FX not found"]


def test_an_fx_that_went_on_with_a_bad_param_counts_but_warns():
    applied, warnings = fx_chain_warnings(_response([
        {"track_index": 2, "track_name": "Vox", "fx_added": [
            {"name": "ReaEQ", "fx_index": 0,
             "params_set": [{"index": 99, "error": "Invalid parameter index"},
                            {"name": "Gain", "error": "Parameter not found"}],
             "named_config_set": [{"key": "BANDTYPE4", "requested": "4", "value": "8", "ok": False},
                                  {"error": "named_config requires REAPER 6.37+"}]}]},
    ]))
    assert applied == {2}
    assert warnings == [
        "track 2 (Vox): ReaEQ: param 99: Invalid parameter index",
        "track 2 (Vox): ReaEQ: param Gain: Parameter not found",
        "track 2 (Vox): ReaEQ: BANDTYPE4 asked for '4', reads back '8'",
        "track 2 (Vox): ReaEQ: named_config requires REAPER 6.37+",
    ]


def test_flat_lists_and_odd_responses():
    assert fx_list_warnings("MIX: Hall", {"data": {"fx_added": [{"name": "ReaVerbate", "error": "FX not found"}]}}) \
        == ["MIX: Hall: ReaVerbate: FX not found"]
    assert fx_list_warnings("master", None) == []
    assert fx_chain_warnings({}) == (set(), [])
