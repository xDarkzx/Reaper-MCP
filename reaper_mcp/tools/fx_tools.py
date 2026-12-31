import json

from mcp.server.fastmcp import FastMCP
from reaper_mcp_shared.error_codes import ReaperMCPError, ErrorCode
from reaper_mcp_shared.constants import MAX_SCAN_PARAMS
from reaper_mcp_shared.plugin_cache import infer_curve, load_cached_map, save_cached_map


MASTER_TRACK_INDEX = -1


def _check_track_index(track_index: int) -> None:
    """FX tools address the master track as index -1."""
    if track_index < MASTER_TRACK_INDEX:
        raise ReaperMCPError(
            ErrorCode.VALUE_OUT_OF_RANGE,
            "track_index must be >= 0, or -1 for the master track",
        )


_MAX_FX_REMOVE_ENTRIES = 200
_FX_REMOVE_SELECTORS = ("all", "fx_index", "fx_indices")


def _is_index(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _normalize_fx_remove_entries(entries) -> list[dict]:
    """Validate fx_remove_batch entries and return them in the shape the Lua
    handler expects: track_index plus either all=True or a fx_indices list.

    Each entry must carry exactly one selector (all / fx_index / fx_indices).
    """
    if not isinstance(entries, list) or len(entries) == 0:
        raise ReaperMCPError(ErrorCode.INVALID_PARAMETER, "entries must be a non-empty JSON array")
    if len(entries) > _MAX_FX_REMOVE_ENTRIES:
        raise ReaperMCPError(
            ErrorCode.VALUE_OUT_OF_RANGE,
            f"Too many entries: {len(entries)} (max {_MAX_FX_REMOVE_ENTRIES})",
        )

    normalized = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict) or "track_index" not in entry:
            raise ReaperMCPError(ErrorCode.INVALID_PARAMETER, f"Entry {i} missing track_index")
        track_index = entry["track_index"]
        if not isinstance(track_index, int) or isinstance(track_index, bool):
            raise ReaperMCPError(ErrorCode.INVALID_PARAMETER, f"Entry {i}: track_index must be an int")
        _check_track_index(track_index)

        selectors = [key for key in _FX_REMOVE_SELECTORS if key in entry]
        if len(selectors) != 1:
            raise ReaperMCPError(
                ErrorCode.INVALID_PARAMETER,
                f"Entry {i} needs exactly one of: {', '.join(_FX_REMOVE_SELECTORS)}",
            )

        selector = selectors[0]
        if selector == "all":
            if entry["all"] is not True:
                raise ReaperMCPError(ErrorCode.INVALID_PARAMETER, f"Entry {i}: all must be true")
            normalized.append({"track_index": track_index, "all": True})
        elif selector == "fx_index":
            if not _is_index(entry["fx_index"]):
                raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, f"Entry {i}: fx_index must be an int >= 0")
            normalized.append({"track_index": track_index, "fx_indices": [entry["fx_index"]]})
        else:
            indices = entry["fx_indices"]
            if not isinstance(indices, list) or not indices or not all(_is_index(v) for v in indices):
                raise ReaperMCPError(
                    ErrorCode.VALUE_OUT_OF_RANGE,
                    f"Entry {i}: fx_indices must be a non-empty array of ints >= 0",
                )
            normalized.append({"track_index": track_index, "fx_indices": sorted(set(indices), reverse=True)})
    return normalized


def register(mcp: FastMCP):
    from reaper_mcp.main import client

    @mcp.tool()
    async def fx_remove_batch(entries: str) -> dict:
        """Remove one FX, several, or a whole chain, across one or many tracks, in one call.

        Args:
            entries: JSON array. Each entry has track_index (-1 = master) plus
                     exactly one of:
                       {"track_index":-1, "all":true}            clear the whole chain
                       {"track_index":2, "fx_index":3}           remove one FX
                       {"track_index":2, "fx_indices":[0,3,4]}   remove several
                     Indices refer to each chain as it is when the call starts;
                     deletion order is handled for you, so entries can overlap
                     or come in any order. A bad track or index is recorded in
                     the response's errors array and does not abort the rest.
        """
        try:
            parsed = json.loads(entries)
        except (json.JSONDecodeError, TypeError):
            raise ReaperMCPError(ErrorCode.INVALID_PARAMETER, "Invalid entries JSON")
        normalized = _normalize_fx_remove_entries(parsed)
        return await client.execute("fx_remove_batch", entries=json.dumps(normalized))

    @mcp.tool()
    async def fx_get_chain(track_index: int) -> dict:
        """Get FX chain for a track (names, enabled, presets, param counts).

        Args:
            track_index: 0-based track index, or -1 for the master track.
        """
        _check_track_index(track_index)
        return await client.execute("fx_get_chain", track_index=track_index)

    @mcp.tool()
    async def fx_get_params(track_index: int, fx_index: int, max_results: int = 300) -> dict:
        """Get all parameters of an FX plugin (names, values, formatted display).

        Automatically filters out junk params (Internal, MIDI CC, unused FabFilter bands)
        to keep context size small.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: 0-based FX chain index.
            max_results: Cap on returned (post-filter) params (default 300,
                hard ceiling 2000) — junk filtering handles the common case
                (e.g. FabFilter Pro-Q's ~500 params), this is the backstop
                for any plugin with a genuinely large number of real params.
                `truncated` in the response says whether more exist.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")
        if max_results <= 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "max_results must be > 0")
        if max_results > 2000:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE,
                                 "max_results cannot exceed 2000 (would blow context size)")
        return await client.execute(
            "fx_get_params", track_index=track_index, fx_index=fx_index, max_results=max_results,
        )

    @mcp.tool()
    async def fx_scan_params(track_index: int, fx_index: int) -> dict:
        """On-demand fallback: sweep a plugin's parameters to learn their real
        range/units/curve shape, when you're genuinely unsure and about to
        guess. NOT a general "understand this plugin" tool, and not something
        to call routinely or proactively on every plugin you touch.

        Scope: this answers "what range/units does this specific parameter
        actually use" (calibration) — nothing more. It does not explain what
        a parameter *means* or what a plugin is *for*; reasoning about a
        plugin's purpose and a vaguely-named control ("Character," "Drive")
        is something you're already equipped to do from general knowledge,
        the same way you already handle FabFilter without this tool. Reach
        for fx_scan_params only when that reasoning genuinely isn't enough —
        e.g. an obscure/freeware plugin with no clear labeling, or a
        specific parameter whose behavior turned out to be surprising (see
        docs/superpowers/specs/2026-08-06-vst-param-autoscan-design.md for
        the reasoning behind this scope).

        Caches the result by plugin name, so repeat scans of the same plugin
        (even in a different project) return instantly from the on-disk
        cache instead of touching REAPER again. Briefly writes and restores
        every parameter's value during the sweep, and can take longer on
        plugins with many parameters — another reason this is deliberately
        separate from fx_get_params rather than folded into routine reads.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: 0-based FX chain index.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")

        chain = await client.execute("fx_get_chain", track_index=track_index)
        fx_list = chain.get("data", {}).get("fx_chain", [])
        if not 0 <= fx_index < len(fx_list):
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index out of range for this track")
        plugin_name = fx_list[fx_index]["name"]

        cached = load_cached_map(plugin_name)
        if cached is not None:
            return {**cached, "from_cache": True}

        result = await client.execute_long(
            "fx_scan_params", track_index=track_index, fx_index=fx_index, max_params=MAX_SCAN_PARAMS,
        )
        scan_data = result.get("data", {})
        params = []
        for entry in scan_data.get("params", []):
            step_count = entry.get("step_count")
            curve, unit = infer_curve(entry["samples"], step_count)
            params.append({
                "index": entry["index"],
                "name": entry["name"],
                "samples": entry["samples"],
                "step_count": step_count,
                "inferred_curve": curve,
                "inferred_unit": unit,
            })
        truncated = bool(scan_data.get("truncated", False))
        save_cached_map(plugin_name, params, truncated)
        return {
            "plugin_name": plugin_name,
            "truncated": truncated,
            "params": params,
            "from_cache": False,
        }

    @mcp.tool()
    async def fx_enable(track_index: int, fx_index: int) -> dict:
        """Enable an FX plugin.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: 0-based FX chain index.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")
        return await client.execute("fx_enable", track_index=track_index, fx_index=fx_index)

    @mcp.tool()
    async def fx_disable(track_index: int, fx_index: int) -> dict:
        """Bypass an FX plugin.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: 0-based FX chain index.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")
        return await client.execute("fx_disable", track_index=track_index, fx_index=fx_index)

    @mcp.tool()
    async def fx_show_ui(track_index: int, fx_index: int) -> dict:
        """Open FX plugin UI window.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: 0-based FX chain index.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")
        return await client.execute("fx_show_ui", track_index=track_index, fx_index=fx_index)

    @mcp.tool()
    async def fx_get_preset(track_index: int, fx_index: int) -> dict:
        """Get current preset name and count.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: 0-based FX chain index.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")
        return await client.execute("fx_get_preset", track_index=track_index, fx_index=fx_index)

    @mcp.tool()
    async def fx_set_preset(
        track_index: int,
        fx_index: int,
        preset_name: str,
        include_params: bool = False,
    ) -> dict:
        """Load preset by name. Returns the resulting preset, not the parameters.

        The name must match the plugin's own spelling. Some plugins report
        names padded to a fixed width (e.g. KORG TRINITY pads to 16 chars),
        and the padded form is what has to be passed. Take the name from
        fx_get_preset or fx_navigate_preset rather than from REAPER's
        presets/*.ini, which stores it trimmed.

        If the preset does not actually change, this raises instead of
        reporting success.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: 0-based FX chain index.
            preset_name: Preset name, exactly as the plugin reports it.
            include_params: Also return the plugin's full parameter list.
                Off by default — on large instruments that runs to tens of
                thousands of characters. Use fx_get_params when the
                parameters are what you actually want.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")
        if not preset_name:
            raise ReaperMCPError(ErrorCode.MISSING_PARAMETER, "preset_name cannot be empty")
        return await client.execute(
            "fx_set_preset",
            track_index=track_index,
            fx_index=fx_index,
            preset_name=preset_name,
            include_params=include_params,
        )

    @mcp.tool()
    async def fx_navigate_preset(track_index: int, fx_index: int, direction: int) -> dict:
        """Step to next/previous preset.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: 0-based FX chain index.
            direction: 1=next, -1=previous.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")
        if direction not in (-1, 1):
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "Direction must be 1 (next) or -1 (previous)")
        return await client.execute("fx_navigate_preset", track_index=track_index, fx_index=fx_index, direction=direction)

    @mcp.tool()
    async def fx_get_instrument(track_index: int) -> dict:
        """Find VSTi instrument on track. Returns index + params, or -1 if none.

        Args:
            track_index: 0-based track index, or -1 for the master track.
        """
        _check_track_index(track_index)
        return await client.execute("fx_get_instrument", track_index=track_index)

    @mcp.tool()
    async def fx_move(track_index: int, fx_index: int, new_index: int) -> dict:
        """Move FX to different position in chain.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: Current FX index.
            new_index: Target position.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")
        if new_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "new_index must be >= 0")
        return await client.execute("fx_move", track_index=track_index, fx_index=fx_index, new_index=new_index)

    @mcp.tool()
    async def fx_rename(track_index: int, fx_index: int, new_name: str) -> dict:
        """Rename an FX instance's display label (cosmetic — plugin unchanged).

        Use it to label FX so they're easy to find in the chain. The mix
        engines show their own FX as "[MIX] <plugin>", but they recognise
        their FX by a GUID record, not the name, so any label is safe here,
        including one that starts with "[MIX] ".

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: FX slot within the chain.
            new_name: New display name. Max 1000 characters.

        Requires REAPER 6.37+ (for TrackFX_SetNamedConfigParm with
        "renamed_name"). Older REAPER versions will error out cleanly.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")
        if not new_name:
            raise ReaperMCPError(ErrorCode.INVALID_PARAMETER, "new_name must be non-empty")
        if len(new_name) > 1000:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "new_name must be <= 1000 chars")
        return await client.execute(
            "fx_rename",
            track_index=track_index, fx_index=fx_index, new_name=new_name,
        )

    @mcp.tool()
    async def fx_get_pin_mappings(track_index: int, fx_index: int) -> dict:
        """Read-only inspection of an FX plugin's audio input and output pin mappings.

        Returns the track channels wired to each FX pin via TrackFX_GetPinMappings.
        Use this to verify existing sidechain routing without modifying anything —
        e.g. confirm that Pro-Q 4's sidechain input pins are receiving channels 3/4
        before running automated parameter optimisation.

        Each pin entry includes:
          - ``pin`` — 0-based pin index
          - ``track_channels`` — list of 1-based track channel numbers connected
          - ``low32_raw`` / ``high32_raw`` — raw bitmasks for full lossless round-trips

        Requires REAPER >= 6.0 (TrackFX_GetPinMappings).

        Args:
            track_index: 0-based track index, or -1 for the master track.
            fx_index: 0-based FX chain index.
        """
        _check_track_index(track_index)
        if fx_index < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "fx_index must be >= 0")
        return await client.execute(
            "fx_get_pin_mappings",
            track_index=track_index, fx_index=fx_index,
        )
