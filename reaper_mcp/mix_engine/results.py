"""Turn the FX handlers' read-backs into warnings the engines can report.

setup_fx_chain, setup_effect_bus and setup_master_chain report every FX
they couldn't add, every param they couldn't set and every named_config
value that didn't read back. The engines used to throw those responses away
and count what they had *sent*, so a mix with a missing plugin or a
high-pass that never switched on still came back as fully applied (#51).
"""


def _data(response) -> dict:
    if isinstance(response, dict):
        return response.get("data", response)
    return {}


def fx_warnings(where: str, fx: dict) -> list[str]:
    """Warnings for one FX entry of a handler's response."""
    name = fx.get("name") or "FX"
    if fx.get("error"):
        return [f"{where}: {name}: {fx['error']}"]
    warnings = []
    for p in fx.get("params_set") or []:
        if p.get("error"):
            label = p.get("name") if p.get("name") is not None else p.get("index")
            warnings.append(f"{where}: {name}: param {label}: {p['error']}")
    for c in fx.get("named_config_set") or []:
        if c.get("error"):
            warnings.append(f"{where}: {name}: {c['error']}")
        elif not c.get("ok", True):
            warnings.append(
                f"{where}: {name}: {c.get('key')} asked for {c.get('requested')!r}, "
                f"reads back {c.get('value')!r}"
            )
    return warnings


def fx_chain_warnings(response) -> tuple[set[int], list[str]]:
    """For a setup_fx_chain response: the track indices whose every FX was
    added cleanly, and the warnings for the rest."""
    applied: set[int] = set()
    warnings: list[str] = []
    for track in _data(response).get("summary") or []:
        ti = track.get("track_index")
        where = f"track {ti}" + (f" ({track['track_name']})" if track.get("track_name") else "")
        if track.get("error"):
            warnings.append(f"{where}: {track['error']}")
            continue
        track_warnings = []
        for fx in track.get("fx_added") or []:
            track_warnings.extend(fx_warnings(where, fx))
        warnings.extend(track_warnings)
        if not any(fx.get("error") for fx in track.get("fx_added") or []):
            applied.add(ti)
    return applied, warnings


def fx_list_warnings(where: str, response, key: str = "fx_added") -> list[str]:
    """Warnings for a handler that returns a flat FX list (bus, master)."""
    warnings = []
    for fx in _data(response).get(key) or []:
        warnings.extend(fx_warnings(where, fx))
    return warnings
