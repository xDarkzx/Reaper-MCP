"""Mix engine — per-style automated mix pipeline.

Two paths:
  - v2 catalog (25 styles in `catalog/`) — resolves live track NAMES to roles via
    aliases and applies per-role EQ/comp/sends/sidechain from the style profile.
    Covers EDM, Rock, Pop, and adjacent electronic genres.
  - Legacy orchestral path — matches track VSTi names against the old
    `profiles.py` dicts for film-score instruments. Used as fallback when
    the style isn't in the v2 catalog.

Auto-detects FabFilter Pro-Q 3 / Pro-C 2 / Pro-R; falls back to REAPER stock
(ReaEQ / ReaComp / ReaVerbate).
"""

import functools
import json
import logging

from reaper_mcp.mix_engine.plugins import get_plugin_profile_for
from reaper_mcp.mix_engine.results import fx_chain_warnings, fx_list_warnings
from reaper_mcp.mix_engine.selection import select_plugins
from reaper_mcp.mix_engine.profiles import (
    VOLUME_STAGING, EQ_PROFILES, COMPRESSION_PROFILES, REVERB_BUSES,
    INSTRUMENT_FAMILIES, SEND_ROUTING,
)

logger = logging.getLogger(__name__)

# Every FX an engine adds gets a visible "[MIX] <plugin>" display name, and
# its GUID is recorded on its track under the engine's owner tag (see
# engine_cleanup in the Lua bridge). Cleanup goes by that record, never by
# the name, so a user's own "[MIX] ..." FX or "MIX: ..." track is safe.
_MIX_FX_PREFIX = "[MIX] "

# Display-name prefix of the reverb buses engine_mix creates.
_REVERB_BUS_PREFIX = "MIX:"

# Owner tags. Each engine cleans up what it owns: a fresh engine_mix
# replaces its own FX and engine_fix_mix's corrective EQ on the tracks;
# engine_master replaces its own master chain and engine_fix_mix's.
OWNER_MIX = "mix"
OWNER_MASTER = "master"
OWNER_FIX = "fix_mix"


def _tag_mix_fx(entry: dict, owner: str = OWNER_MIX) -> dict:
    """Return a copy of an fx_chain entry tagged as the engine's: display
    name `[MIX] <plugin>` (unless one is set) and ownership by `owner`."""
    tagged = dict(entry)
    if tagged.get("name") and not tagged.get("renamed_name"):
        tagged["renamed_name"] = f"{_MIX_FX_PREFIX}{tagged['name']}"
    tagged["owner"] = owner
    return tagged


@functools.lru_cache(maxsize=1)
def legacy_engine_fx_names() -> tuple[str, ...]:
    """Every display name an engine could have given an FX before ownership
    records existed: "[MIX] " + each plugin name the plugin profiles and
    the master chain builder emit, for every plugin family. Derived from
    the builders themselves, so a new plugin is covered automatically.
    Used only on tracks with no ownership record (mixed by an older
    version), so a re-run there still replaces the old engine FX.
    """
    from reaper_mcp.mix_engine.detect import PluginSuite
    from reaper_mcp.mix_engine.master import _build_master_fx_chain
    from reaper_mcp.mix_engine.profiles_v2 import CompProfile, MasteringChain
    from reaper_mcp.mix_engine.selection import PluginSelection

    spec = MasteringChain(
        stereo_width=1.5, low_shelf_db=1.0, high_shelf_db=1.0,
        bus_comp=CompProfile(threshold_db=-10.0, ratio=2.0, attack_ms=10.0,
                             release_ms=100.0, makeup_db=0.0, knee_db=0.0),
    )
    names = set()
    for suite in PluginSuite:
        selection = PluginSelection.uniform(suite)
        profile = get_plugin_profile_for(selection)
        names.add(profile.eq_fx_chain_entry({"hp_freq": 100.0})["name"])
        names.add(profile.compression_fx_chain_entry({})["name"])
        names.add(profile.reverb_fx_chain_entry({})["name"])
        names.update(e["name"] for e in _build_master_fx_chain(spec, selection))
    return tuple(sorted(f"{_MIX_FX_PREFIX}{n}" for n in names if n))


async def engine_cleanup(client, owners: list[str], track_indices: list[int],
                         buses: bool = False, legacy: bool = True) -> dict:
    """Remove the FX (and optionally the reverb buses) the given owners added.

    Runs in the bridge in one undo step. FX are matched by ownership record.
    With `legacy`, tracks mixed before records existed are cleaned by the
    engines' old display names, which can't tell one engine's FX from
    another's: pass legacy=False when only one engine's FX may go. An
    older "MIX:" bus is deleted only if it has no items and only engine FX
    on it; otherwise it is kept and listed in `kept_buses`.
    """
    result = await client.execute(
        "engine_cleanup",
        owners=json.dumps(owners),
        track_indices=json.dumps(sorted(set(track_indices))),
        buses=buses,
        legacy_names=json.dumps(list(legacy_engine_fx_names()) if legacy else []),
        legacy_bus_prefix=_REVERB_BUS_PREFIX,
    )
    data = result.get("data", result) if isinstance(result, dict) else {}
    removed = data.get("fx_removed") or []
    buses_removed = data.get("buses_removed") or []
    if removed or buses_removed:
        logger.info("Cleanup: %d FX removed, %d buses deleted", len(removed), len(buses_removed))
    return {
        "fx_removed": len(removed),
        "buses_removed": [b.get("name") for b in buses_removed],
        "kept_buses": data.get("kept_buses") or [],
    }


async def run_mix_pipeline(
    client,
    track_map: dict,
    style: str = "",
    clean: bool = True,
) -> dict:
    """Run the full mix pipeline.

    Dispatches to v2 catalog path if `style` is registered there, else falls
    back to the legacy orchestral path.

    Args:
        client: ReaperClient for IPC.
        track_map: {str(track_index): instrument_name} from live REAPER tracks.
                   Used only by the legacy path.
        style: Style name. If in v2 catalog → v2 path. Empty or orchestral → legacy.
        clean: Remove existing mix FX before applying.

    Returns:
        Summary dict: {success, path, plugin_suite, ...per-path counts...}.
    """
    # Load the v2 catalog on first call
    import reaper_mcp.mix_engine.catalog  # noqa: F401 — populates STYLE_PROFILES
    from reaper_mcp.mix_engine.profiles_v2 import get_profile as get_v2_profile

    v2_profile = get_v2_profile(style) if style else None

    selection = await select_plugins(client)
    plugin_profile = get_plugin_profile_for(selection)
    logger.info("Mix engine plugin families: %s", selection.summary()["plugin_families"])

    if v2_profile is not None:
        logger.info("Mix path: v2 catalog (%s / family=%s)", v2_profile.name, v2_profile.family)
        return await _run_v2_pipeline(client, v2_profile, plugin_profile, selection, clean)

    logger.info("Mix path: legacy orchestral (style=%r)", style)
    return await _run_legacy_pipeline(client, track_map, plugin_profile, selection, clean)


# ════════════════════════════════════════════════════════════════════
#  v2 PATH — catalog-driven, role-based, sidechain-aware
# ════════════════════════════════════════════════════════════════════

async def _run_v2_pipeline(client, profile, plugin_profile, selection, clean):
    from reaper_mcp.mix_engine.profiles_v2 import resolve_roles

    # 1. Get live tracks with names
    live = await client.execute("track_get_all")
    live_data = live.get("data", live)
    live_tracks = live_data.get("tracks", [])
    if not live_tracks:
        return {"success": False, "error": "No tracks in REAPER project"}

    # 2. Resolve tracks to roles via the style's aliases.
    #    resolve_roles wants [{"index": int, "name": str}]; track_get_all already returns that shape.
    role_map = resolve_roles(profile, live_tracks)  # {track_idx: role_name}
    if not role_map:
        return {
            "success": False,
            "error": f"No track names matched any role in style '{profile.name}'. "
                     f"Rename tracks to include role keywords (kick, snare, sub, pad, lead, vocal, etc).",
            "available_roles": sorted(profile.instrument_roles.keys()),
        }

    # 3. Clean what earlier engine runs added. Deleting the old reverb buses
    #    shifts every track below them, so the roles are resolved again
    #    from a fresh track list: reusing the indices from step 2 put the
    #    mix on the wrong tracks, and configure_tracks then created empty
    #    tracks for the indices past the end (#51).
    warnings: list[str] = []
    cleanup = None
    if clean:
        cleanup = await _clean_mix_fx_generic(client, list(role_map.keys()))
        live = await client.execute("track_get_all")
        live_data = live.get("data", live)
        live_tracks = live_data.get("tracks", [])
        role_map = resolve_roles(profile, live_tracks)
        if not role_map:
            return {"success": False, "error": "No tracks matched a role after cleanup",
                    "cleanup": cleanup}

    # 4. Apply per-role volume, EQ, compression
    vol_count = await _v2_apply_volume(client, profile, role_map)
    eq_count = await _v2_apply_eq(client, profile, role_map, plugin_profile, warnings)
    comp_count = await _v2_apply_comp(client, profile, role_map, plugin_profile, warnings)
    pan_count = await _v2_apply_pan(client, profile, role_map)

    # 5. Create reverb buses per the profile's reverb_buses dict (fall back to defaults)
    bus_indices = await _v2_create_reverb_buses(client, profile, plugin_profile, warnings)

    # 6. Route sends from each role's .sends list
    send_count = await _v2_route_sends(client, profile, role_map, bus_indices)

    # 7. Apply sidechain specs via the existing setup_sidechain handler
    sidechains_applied = await _v2_apply_sidechains(client, profile, role_map, warnings)

    # Tracks that matched no role got none of the above — no volume/EQ/comp,
    # and any sidechain relying on them (e.g. kick->bass) silently never
    # fires. Surface this instead of a quiet partial mix: a track named
    # "Drums" (a single combined drum-machine track — very common) will
    # never match "kick" (aliases are kick/bd/bass drum/kik only), so a
    # trap mix can report success with 0 sidechains and no indication why.
    unmatched = [
        {"index": t["index"], "name": t.get("name", "")}
        for t in live_tracks
        if t["index"] not in role_map
    ]

    return {
        "success": True,
        "path": "v2_catalog",
        "style": profile.name,
        "family": profile.family,
        **selection.summary(),
        "tracks_matched": len(role_map),
        "role_map": {ti: role for ti, role in sorted(role_map.items())},
        "unmatched_tracks": unmatched,
        "volume_staged": vol_count,
        "pan_applied": pan_count,
        "eq_applied": eq_count,
        "compression_applied": comp_count,
        "reverb_buses": list(bus_indices.keys()),
        "sends_created": send_count,
        "sidechains_applied": sidechains_applied,
        "cleanup": cleanup,
        "warnings": warnings,
    }


async def _v2_apply_volume(client, profile, role_map) -> int:
    tracks_config = []
    for ti, role_name in role_map.items():
        role = profile.instrument_roles.get(role_name)
        if role is None:
            continue
        tracks_config.append({"track_index": ti, "volume_db": role.volume_db})
    if tracks_config:
        await client.execute("configure_tracks", tracks=json.dumps(tracks_config),
                             create_missing=False)
    return len(tracks_config)


async def _v2_apply_pan(client, profile, role_map) -> int:
    tracks_config = []
    for ti, role_name in role_map.items():
        role = profile.instrument_roles.get(role_name)
        if role is None or role.pan == 0.0:
            continue
        tracks_config.append({"track_index": ti, "pan": role.pan})
    if tracks_config:
        await client.execute("configure_tracks", tracks=json.dumps(tracks_config),
                             create_missing=False)
    return len(tracks_config)


async def _apply_fx_chain(client, tracks: list[dict], warnings: list[str]) -> int:
    """Run setup_fx_chain and count the tracks whose FX really went on.
    Anything the bridge couldn't do is added to `warnings`."""
    if not tracks:
        return 0
    result = await client.execute("setup_fx_chain", tracks=json.dumps(tracks))
    applied, fx_warns = fx_chain_warnings(result)
    warnings.extend(fx_warns)
    return len(applied)


async def _v2_apply_eq(client, profile, role_map, plugin_profile, warnings) -> int:
    tracks_with_eq = []
    for ti, role_name in role_map.items():
        role = profile.instrument_roles.get(role_name)
        if role is None or role.eq is None:
            continue
        fx_entry = _tag_mix_fx(plugin_profile.eq_fx_chain_entry(role.eq.to_legacy_dict()))
        tracks_with_eq.append({"track_index": ti, "fx_chain": [fx_entry]})
    return await _apply_fx_chain(client, tracks_with_eq, warnings)


async def _v2_apply_comp(client, profile, role_map, plugin_profile, warnings) -> int:
    tracks_with_comp = []
    for ti, role_name in role_map.items():
        role = profile.instrument_roles.get(role_name)
        if role is None or role.comp is None:
            continue
        fx_entry = _tag_mix_fx(plugin_profile.compression_fx_chain_entry(role.comp.to_dict()))
        tracks_with_comp.append({"track_index": ti, "fx_chain": [fx_entry]})
    return await _apply_fx_chain(client, tracks_with_comp, warnings)


async def _v2_create_reverb_buses(client, profile, plugin_profile, warnings) -> dict:
    """Create reverb buses per the style's `reverb_buses`, or defaults."""
    from reaper_mcp.mix_engine.profiles_v2 import DEFAULT_REVERB_BUSES
    buses = profile.reverb_buses or DEFAULT_REVERB_BUSES

    bus_indices: dict[str, int] = {}
    for bus_name, reverb_bus in buses.items():
        display_name = f"{_REVERB_BUS_PREFIX} {bus_name.title()}"
        config_dict = reverb_bus.to_dict()
        fx_entry = _tag_mix_fx(plugin_profile.reverb_fx_chain_entry(config_dict))

        result = await client.execute(
            "setup_effect_bus",
            bus_name=display_name,
            fx_chain=json.dumps([fx_entry]),
            sends_from=json.dumps([]),
            bus_volume_db=0.0,
            bus_color=json.dumps(list(reverb_bus.color)),
            owner=OWNER_MIX,
        )
        data = result.get("data", result)
        warnings.extend(fx_list_warnings(display_name, result))
        bus_track_idx = data.get("bus_track_index")
        if bus_track_idx is not None:
            bus_indices[bus_name] = bus_track_idx
        else:
            warnings.append(f"{display_name}: the bus was not created")
    return bus_indices


async def _v2_route_sends(client, profile, role_map, bus_indices) -> int:
    sends = []
    missing_buses = set()
    for ti, role_name in role_map.items():
        role = profile.instrument_roles.get(role_name)
        if role is None:
            continue
        for rvsend in role.sends:
            bus_ti = bus_indices.get(rvsend.bus)
            if bus_ti is None:
                missing_buses.add((role_name, rvsend.bus))
                continue
            sends.append({
                "source_track": ti,
                "dest_track": bus_ti,
                "volume_db": rvsend.send_db,
            })
    for role_name, bus_name in missing_buses:
        logger.warning(
            "Style profile references reverb bus '%s' for role '%s', but no such bus "
            "was created — send skipped. Check profile.reverb_buses.",
            bus_name, role_name,
        )
    if sends:
        await client.execute("setup_routing", sends=json.dumps(sends))
    return len(sends)


async def _v2_apply_sidechains(client, profile, role_map, warnings=None) -> int:
    """For each SidechainSpec in the profile, find source+target tracks by role
    and invoke setup_sidechain.

    If a role resolves to multiple live tracks, we use the FIRST source track
    as the trigger (one sidechain source avoids pumping chaos) but apply the
    duck to EVERY matched target track (so all pads/bass tracks duck uniformly).

    Specs that reference roles not present in the live project are logged and
    skipped — so the user can see in the result which sidechains didn't wire up.
    """
    if not profile.sidechain:
        return 0

    role_to_tracks: dict[str, list[int]] = {}
    for ti, role in role_map.items():
        role_to_tracks.setdefault(role, []).append(ti)

    applied = 0
    for spec in profile.sidechain:
        src_list = role_to_tracks.get(spec.source, [])
        tgt_list = role_to_tracks.get(spec.target, [])
        if not src_list:
            logger.info(
                "Sidechain %s→%s skipped: source role '%s' not found on any live track",
                spec.source, spec.target, spec.source,
            )
            continue
        if not tgt_list:
            logger.info(
                "Sidechain %s→%s skipped: target role '%s' not found on any live track",
                spec.source, spec.target, spec.target,
            )
            continue

        src_ti = src_list[0]
        for tgt_ti in tgt_list:
            if src_ti == tgt_ti:
                continue
            try:
                await client.execute(
                    "setup_sidechain",
                    source_track=src_ti,
                    target_track=tgt_ti,
                    amount=spec.amount,
                    attack_ms=spec.attack_ms,
                    release_ms=spec.release_ms,
                )
                applied += 1
            except Exception as e:
                logger.warning(
                    "Sidechain %s→%s on tracks %d→%d failed: %s",
                    spec.source, spec.target, src_ti, tgt_ti, e,
                )
                if warnings is not None:
                    warnings.append(
                        f"sidechain {spec.source}→{spec.target} on tracks "
                        f"{src_ti}→{tgt_ti} failed: {e}"
                    )
    return applied


# ════════════════════════════════════════════════════════════════════
#  LEGACY PATH — dict-based, orchestral, unchanged behavior
# ════════════════════════════════════════════════════════════════════

async def _run_legacy_pipeline(client, track_map, plugin_profile, selection, clean):
    warnings: list[str] = []
    cleanup = None
    if clean:
        cleanup = await _clean_mix_fx(client, track_map, plugin_profile)
        # Deleting the old reverb buses shifts the tracks below them, so the
        # map is rebuilt from the project as it is now (see the v2 path).
        from reaper_mcp.tools.compose_helpers import _build_live_track_map
        live = await client.execute("get_track_instruments")
        live_data = live.get("data", live)
        track_map = _build_live_track_map(live_data.get("tracks", []))

    vol_applied = await _apply_volume_staging(client, track_map)
    eq_applied = await _apply_eq(client, track_map, plugin_profile, warnings)
    comp_applied = await _apply_compression(client, track_map, plugin_profile, warnings)
    bus_indices = await _create_reverb_buses(client, plugin_profile, warnings)
    sends_created = await _route_sends(client, track_map, bus_indices)

    return {
        "success": True,
        "path": "legacy_orchestral",
        **selection.summary(),
        "volume_staged": vol_applied,
        "eq_applied": eq_applied,
        "compression_applied": comp_applied,
        "reverb_buses": list(bus_indices.keys()),
        "sends_created": sends_created,
        "cleanup": cleanup,
        "warnings": warnings,
    }


async def _clean_mix_fx_generic(client, track_indices: list[int]) -> dict:
    """Remove what earlier engine_mix / engine_fix_mix runs added to the
    given tracks, and engine_mix's reverb buses.

    Goes by ownership record (see engine_cleanup), so FX and tracks the
    user added are kept whatever they are named, and so are user FX on
    tracks the engine isn't processing.
    """
    return await engine_cleanup(client, [OWNER_MIX, OWNER_FIX], track_indices, buses=True)


async def _clean_mix_fx(client, track_map: dict, plugin_profile) -> dict:
    return await _clean_mix_fx_generic(client, [int(k) for k in track_map.keys()])


async def _apply_volume_staging(client, track_map: dict) -> int:
    tracks_config = []
    for ti_str, inst_name in track_map.items():
        vol_db = VOLUME_STAGING.get(inst_name)
        if vol_db is not None:
            tracks_config.append({"track_index": int(ti_str), "volume_db": vol_db})
    if tracks_config:
        await client.execute("configure_tracks", tracks=json.dumps(tracks_config),
                             create_missing=False)
    return len(tracks_config)


async def _apply_eq(client, track_map: dict, plugin_profile, warnings: list[str]) -> int:
    tracks_with_eq = []
    for ti_str, inst_name in track_map.items():
        eq_profile = EQ_PROFILES.get(inst_name)
        if not eq_profile:
            continue
        fx_entry = _tag_mix_fx(plugin_profile.eq_fx_chain_entry(eq_profile))
        tracks_with_eq.append({"track_index": int(ti_str), "fx_chain": [fx_entry]})
    return await _apply_fx_chain(client, tracks_with_eq, warnings)


async def _apply_compression(client, track_map: dict, plugin_profile, warnings: list[str]) -> int:
    tracks_with_comp = []
    for ti_str, inst_name in track_map.items():
        comp_profile = COMPRESSION_PROFILES.get(inst_name)
        if not comp_profile:
            continue
        fx_entry = _tag_mix_fx(plugin_profile.compression_fx_chain_entry(comp_profile))
        tracks_with_comp.append({"track_index": int(ti_str), "fx_chain": [fx_entry]})
    return await _apply_fx_chain(client, tracks_with_comp, warnings)


async def _create_reverb_buses(client, plugin_profile, warnings: list[str]) -> dict:
    bus_indices = {}
    for bus_name, config in REVERB_BUSES.items():
        display_name = f"{_REVERB_BUS_PREFIX} {bus_name.title()}"
        color = config.get("color", [128, 128, 128])
        fx_entry = _tag_mix_fx(plugin_profile.reverb_fx_chain_entry(config))
        result = await client.execute(
            "setup_effect_bus",
            bus_name=display_name,
            fx_chain=json.dumps([fx_entry]),
            sends_from=json.dumps([]),
            bus_volume_db=0.0,
            bus_color=json.dumps(color),
            owner=OWNER_MIX,
        )
        data = result.get("data", result)
        warnings.extend(fx_list_warnings(display_name, result))
        bus_track_idx = data.get("bus_track_index")
        if bus_track_idx is not None:
            bus_indices[bus_name] = bus_track_idx
        else:
            warnings.append(f"{display_name}: the bus was not created")
    return bus_indices


async def _route_sends(client, track_map: dict, bus_indices: dict) -> int:
    sends = []
    for ti_str, inst_name in track_map.items():
        family = INSTRUMENT_FAMILIES.get(inst_name)
        if not family:
            continue
        ti = int(ti_str)
        for bus_name, bus_ti in bus_indices.items():
            routing = SEND_ROUTING.get(bus_name, {})
            send_db = routing.get(family)
            if send_db is not None:
                sends.append({"source_track": ti, "dest_track": bus_ti, "volume_db": send_db})
    if sends:
        await client.execute("setup_routing", sends=json.dumps(sends))
    return len(sends)
