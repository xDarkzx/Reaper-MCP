"""Master-bus mastering pipeline.

Chain order (industry standard):
  1. Subtractive HP EQ (20-30 Hz, removes subsonic rumble)
  2. Bus glue compressor (1.5-2:1, slow attack, ~1-2dB GR)
  3. Tonal shelf EQ (low shelf for weight, high shelf for air)
  4. Stereo width (M/S processing, wider for EDM, narrower for rock)
  5. Brick-wall limiter (output ceiling at true_peak_db, push toward target LUFS)

Plugin auto-detection:
  - FabFilter Pro-Q 3 / Pro-C 2 / Pro-L 2 if available
  - REAPER stock (ReaEQ / ReaComp / ReaLimit / JS: Stereo Enhancer) otherwise

LUFS targeting: without a metering pass we cannot automatically dial input
gain. We set the limiter ceiling correctly; user pushes input gain to reach
target LUFS by ear or meter.
"""

import json
import logging

from reaper_mcp.mix_engine.detect import PluginSuite
from reaper_mcp.mix_engine.selection import PluginSelection, select_plugins
from reaper_mcp.mix_engine.profiles_v2 import (
    MasteringChain, CompProfile, get_profile,
)
from reaper_mcp.mix_engine.plugins import (
    ReaperStockProfile, _hz_to_reaeq, _db_to_reaeq_gain, _q_to_reaeq_bw,
    _reaeq_hp_enable, _REAEQ_TYPE_LOW_SHELF, _REAEQ_TYPE_HIGH_SHELF, _REAEQ_TYPE_HP,
    _REAEQ_HP_BW,
)

logger = logging.getLogger(__name__)


async def run_master_pipeline(client, style: str, clean: bool = True) -> dict:
    """Apply a complete mastering chain to the master bus for the given style."""
    profile = get_profile(style)
    if profile is None:
        return {"success": False, "error": f"Unknown style '{style}'"}

    selection = await select_plugins(client)
    spec = profile.mastering

    from reaper_mcp.mix_engine import (
        OWNER_FIX, OWNER_MASTER, _tag_mix_fx, engine_cleanup,
    )
    from reaper_mcp.mix_engine.results import fx_list_warnings

    fx_chain = [_tag_mix_fx(e, OWNER_MASTER) for e in _build_master_fx_chain(spec, selection)]

    # Replace this engine's earlier master chain, and engine_fix_mix's
    # emergency one, by ownership record: never the user's own master FX.
    cleanup = None
    if clean:
        cleanup = await engine_cleanup(client, [OWNER_MASTER, OWNER_FIX], [-1])

    result = await client.execute("setup_master_chain", fx_chain=json.dumps(fx_chain))
    applied = result.get("data", result).get("fx_added", [])
    warnings = fx_list_warnings("master", result)

    return {
        # Not a success if a stage of the chain could not be added at all.
        "success": not any(fx.get("error") for fx in applied),
        "style": style,
        "target_lufs": spec.target_lufs,
        "true_peak_db": spec.true_peak_db,
        "stereo_width": spec.stereo_width,
        "limiter_character": spec.limiter_character,
        **selection.summary(),
        "applied": applied,
        "cleanup": cleanup,
        "warnings": warnings,
    }


def _build_master_fx_chain(spec: MasteringChain, selection: PluginSelection) -> list[dict]:
    """Build the ordered FX chain for the master bus. Each stage comes from the
    plugin family selected for its own category (EQ, compressor, limiter), so a
    preference for one doesn't change the others."""
    eq_ff = selection.family("eq") == PluginSuite.FABFILTER
    comp_ff = selection.family("compressor") == PluginSuite.FABFILTER
    limiter_ff = selection.family("limiter") == PluginSuite.FABFILTER
    chain: list[dict] = []

    # ─── 1. Subtractive EQ: HP + any bus_cuts ───────────────────
    if eq_ff:
        chain.append(_ff_subtractive_eq(spec))
    else:
        chain.append(_rea_subtractive_eq(spec))

    # ─── 2. Bus glue compressor ─────────────────────────────────
    if spec.bus_comp is not None:
        if comp_ff:
            chain.append(_ff_bus_comp(spec.bus_comp))
        else:
            chain.append(_rea_bus_comp(spec.bus_comp))

    # ─── 3. Tonal shelf EQ ──────────────────────────────────────
    if spec.low_shelf_db != 0.0 or spec.high_shelf_db != 0.0:
        if eq_ff:
            chain.append(_ff_tonal_eq(spec))
        else:
            chain.append(_rea_tonal_eq(spec))

    # ─── 4. Stereo width (only if not 1.0) ──────────────────────
    if abs(spec.stereo_width - 1.0) > 0.01:
        chain.append(_stereo_width_fx(spec.stereo_width))

    # ─── 5. Limiter ─────────────────────────────────────────────
    if limiter_ff:
        chain.append(_ff_limiter(spec))
    else:
        chain.append(_rea_limiter(spec))

    return chain


# ────────────────────────── ReaEQ builders ──────────────────────────

def _rea_subtractive_eq(spec: MasteringChain) -> dict:
    """ReaEQ: HP at 25Hz to strip subsonic rumble + optional bus cuts.

    Uses plugins.py's calibrated _hz_to_reaeq/_db_to_reaeq_gain instead of a
    local approximation — the previous local hz_to_reaeq was a pure log map
    (20Hz=0, 24kHz=1), which doesn't match the plugin's actual piecewise
    curve (e.g. it put an intended 80Hz low shelf at 153.6Hz), and the local
    db_to_reaeq was linear where the real scale is exponential.
    """
    params = {
        # Band 5 = high-pass (type/enable set via named_config below)
        12: _hz_to_reaeq(25),        # HP at 25Hz for subsonic
        13: _db_to_reaeq_gain(0.0),
        14: _REAEQ_HP_BW,
        # Silence other bands
        1: _db_to_reaeq_gain(0.0),
        4: _db_to_reaeq_gain(0.0),
        7: _db_to_reaeq_gain(0.0),
        10: _db_to_reaeq_gain(0.0),
    }
    return {"name": "ReaEQ", "params_by_index": params,
            "named_config": {**_reaeq_hp_enable(True), "BANDTYPE4": _REAEQ_TYPE_HP}}


def _rea_tonal_eq(spec: MasteringChain) -> dict:
    """ReaEQ: low shelf for weight, high shelf for air.

    Same calibration fix as _rea_subtractive_eq. This is a separate ReaEQ
    instance whose band 5 defaults to a 100Hz high-pass, so it's explicitly
    disabled via named_config, and its params also parked at 20Hz / 0dB.
    """
    params = {
        # Band 1 = Low shelf
        0: _hz_to_reaeq(spec.low_shelf_freq),
        1: _db_to_reaeq_gain(spec.low_shelf_db),
        2: _q_to_reaeq_bw(0.8),
        # Band 4 = High shelf
        9: _hz_to_reaeq(spec.high_shelf_freq),
        10: _db_to_reaeq_gain(spec.high_shelf_db),
        11: _q_to_reaeq_bw(0.7),
        # Silence band 2/3 and park HP (band 5)
        4: _db_to_reaeq_gain(0.0),
        7: _db_to_reaeq_gain(0.0),
        12: _hz_to_reaeq(20),
        13: _db_to_reaeq_gain(0.0),
    }
    return {"name": "ReaEQ", "params_by_index": params,
            "named_config": {**_reaeq_hp_enable(False),
                             "BANDTYPE0": _REAEQ_TYPE_LOW_SHELF, "BANDENABLED0": "1",
                             "BANDTYPE3": _REAEQ_TYPE_HIGH_SHELF, "BANDENABLED3": "1"}}


def _rea_bus_comp(comp: CompProfile) -> dict:
    """ReaComp — gentle master bus glue.

    Delegates to ReaperStockProfile's corrected compression_fx_chain_entry
    instead of keeping a second, separately-calibrated copy of the same
    param map — this file previously had its own index map here with the
    identical bug (ratio/pre-comp swapped, knee/RMS on the wrong indices)."""
    return ReaperStockProfile().compression_fx_chain_entry(comp.to_dict())


def _rea_limiter(spec: MasteringChain) -> dict:
    """ReaLimit — set ceiling at true_peak_db.

    Threshold and ceiling have different ranges — confirmed live via
    fx_get_params read-back (name + REAPER-formatted display):
      Threshold (0): -60..+12 dB. Default value 0.8333 reads "-0.00 dB".
      Ceiling (1):   -24..0 dB.   Default value 1.0 reads "+0.00 dB".
    Both were previously normalized over the same -60..0 dB range, so an
    intended 0dB threshold (value 1.0 under that wrong range) actually
    landed at +12dB, and an intended -1dB ceiling (0.9833) landed at
    -0.4dB — the limiter's output gain is ceiling-threshold, so the whole
    master was cut by the difference (~12dB), matching a reported -12.36
    dBTP render where ~-1dBTP was intended.
    """
    def norm_threshold(db):
        return max(0.0, min(1.0, (db + 60.0) / 72.0))

    def norm_ceiling(db):
        return max(0.0, min(1.0, (db + 24.0) / 24.0))

    release_norm = {"transparent": 0.5, "warm": 0.7, "punchy": 0.3, "aggressive": 0.2}
    return {
        "name": "ReaLimit",
        "params_by_index": {
            0: norm_threshold(0.0),                 # threshold (input) — user tweaks
            1: norm_ceiling(spec.true_peak_db),      # ceiling
            2: release_norm.get(spec.limiter_character, 0.4),
        },
    }


# ─────────────────────── FabFilter builders ───────────────────────

def _ff_subtractive_eq(spec: MasteringChain) -> dict:
    """Pro-Q 3: HP at 25Hz (low cut)."""
    import math
    LOG_3000 = math.log(3000.0)
    def hz_to_proq3(hz):
        hz = max(10.0, min(30000.0, hz))
        return math.log(hz / 10.0) / LOG_3000

    # Band 0 = low cut at 25Hz
    base = 0
    params = {
        base + 0: 1.0,                       # Used
        base + 1: 1.0,                       # Enabled
        base + 2: hz_to_proq3(25),
        base + 3: 0.5,                       # 0dB (cut not shelf)
        base + 7: 0.5,                       # Q=1
        base + 8: 2.0 / 7.0,                 # Low cut shape
    }
    return {"name": "FabFilter Pro-Q 3", "params_by_index": params}


def _ff_tonal_eq(spec: MasteringChain) -> dict:
    import math
    LOG_3000 = math.log(3000.0)
    def hz_to_proq3(hz):
        hz = max(10.0, min(30000.0, hz))
        return math.log(hz / 10.0) / LOG_3000
    def db_to_proq3(db):
        return max(0.0, min(1.0, 0.5 + db / 60.0))

    params = {}
    # Band 0 = low shelf
    if spec.low_shelf_db != 0.0:
        base = 0
        params.update({
            base + 0: 1.0, base + 1: 1.0,
            base + 2: hz_to_proq3(spec.low_shelf_freq),
            base + 3: db_to_proq3(spec.low_shelf_db),
            base + 7: 0.5,
            base + 8: 1.0 / 7.0,
        })
    # Band 1 = high shelf
    if spec.high_shelf_db != 0.0:
        base = 13
        params.update({
            base + 0: 1.0, base + 1: 1.0,
            base + 2: hz_to_proq3(spec.high_shelf_freq),
            base + 3: db_to_proq3(spec.high_shelf_db),
            base + 7: 0.5,
            base + 8: 3.0 / 7.0,
        })
    return {"name": "FabFilter Pro-Q 3", "params_by_index": params}


def _ff_bus_comp(comp: CompProfile) -> dict:
    import math
    def norm_thresh(db):
        return max(0.0, min(1.0, (db + 60.0) / 60.0))
    def norm_ratio(r):
        return max(0.0, min(1.0, math.log2(max(1.0, r)) / math.log2(20)))
    def norm_attack(ms):
        return max(0.0, min(1.0, math.log10(max(0.005, ms) / 0.005) / math.log10(50000)))
    def norm_release(ms):
        return max(0.0, min(1.0, math.log10(max(0.5, ms) / 0.5) / math.log10(5000)))

    return {
        "name": "FabFilter Pro-C 2",
        "params": {
            "Threshold": norm_thresh(comp.threshold_db),
            "Ratio": norm_ratio(comp.ratio),
            "Attack": norm_attack(comp.attack_ms),
            "Release": norm_release(comp.release_ms),
            "Knee": max(0.0, min(1.0, comp.knee_db / 72.0)),
            "Output Gain": max(0.0, min(1.0, 0.5 + comp.makeup_db / 48.0)),
        },
    }


def _ff_limiter(spec: MasteringChain) -> dict:
    """Pro-L 2 — set output ceiling. Style selects limiter character.

    Pro-L 2's "Output Level" 0.0–1.0 maps to -60 dB → 0 dBTP. A target true
    peak of -1 dBTP is therefore 0.983, not 0.483. The previous formula was
    `0.5 + true_peak_db / 60.0`, which centred at -30 dBTP and clamped the
    limiter ceiling ~30 dB below the intended target — the limiter barely
    engaged. Correct formula: `1.0 + true_peak_db / 60.0` (true_peak_db is
    always ≤ 0, so value always ≤ 1).
    """
    style_to_style = {
        "transparent": 0.0,   # Transparent
        "punchy": 0.2,        # Punchy
        "aggressive": 0.6,    # Aggressive
        "warm": 0.4,          # Warm
    }
    return {
        "name": "FabFilter Pro-L 2",
        "params": {
            "Output Level": max(0.0, min(1.0, 1.0 + spec.true_peak_db / 60.0)),
            "Style": style_to_style.get(spec.limiter_character, 0.0),
        },
    }


# ─────────────────────── Stereo width (suite-agnostic) ──────────────

def _stereo_width_fx(width: float) -> dict:
    """Use JS: 'Stereo Enhancer' (built into REAPER). Width 1.0 = neutral.

    If the preferred plugin is missing REAPER will fail to add it — that's
    fine, the chain continues without the width stage.
    """
    # JS: Stereo Enhancer's param 0 range: 0.0 = mono, 0.5 = normal, 1.0 = max width.
    # width=1.0 (neutral) maps to norm=0.5; each +/-1.0 of width moves norm by
    # +/-0.5. Catalog values run ~1.0-1.2, e.g. width=1.2 -> norm=0.6.
    norm = 0.5 + (width - 1.0) * 0.5
    norm = max(0.0, min(1.0, norm))
    return {
        "name": "JS: Stereo Enhancer",
        "params_by_index": {0: norm},
    }
