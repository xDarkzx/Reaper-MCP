"""Automation envelope tools — read/write track volume/pan/mute + FX param envelopes."""

import json
import logging

from mcp.server.fastmcp import FastMCP
from reaper_mcp_shared.error_codes import ReaperMCPError, ErrorCode
from reaper_mcp_shared.constants import MAX_ENVELOPE_POINTS_PER_CALL

logger = logging.getLogger(__name__)

# Valid named track envelopes (case-sensitive, must match REAPER's label)
_TRACK_ENVELOPE_NAMES = {
    "Volume", "Pan", "Mute", "Width",
    "Volume (Pre-FX)", "Pan (Pre-FX)", "Width (Pre-FX)",
}

MASTER_TRACK_INDEX = -1


def _check_track_index(track_index: int) -> None:
    """Envelope tools address the master track as index -1."""
    if track_index < MASTER_TRACK_INDEX:
        raise ReaperMCPError(
            ErrorCode.VALUE_OUT_OF_RANGE,
            "track_index must be >= 0, or -1 for the master track",
        )


_GAIN_ENVELOPES = {"Volume", "Volume (Pre-FX)", "Width", "Width (Pre-FX)"}
_PAN_ENVELOPES = {"Pan", "Pan (Pre-FX)"}

# Subset of _GAIN_ENVELOPES actually measured in dB, where an all-zero batch
# is almost certainly an AI unit-conversion mistake (see _validate_gain_batch).
# Width isn't dB-based at all — 0.0 width means "collapsed to mono", a
# perfectly ordinary intentional request, not silence.
_DB_ENVELOPES = {"Volume", "Volume (Pre-FX)"}


def _validate_envelope_value(value: float, envelope_name: str, is_fx_param: bool, index: int):
    """Catch the most common wrong-unit mistake before it reaches REAPER:
    writing a raw dB number (which is negative, e.g. -6, -138) straight into
    a gain envelope's `value`, which is linear gain and can never be
    negative. A silent write here doesn't error — it just corrupts the
    track (negative/zero gain reads as silence or worse), so this has to be
    caught at the boundary, not discovered after the fact.

    IMPORTANT — do NOT clamp negative dB values to 0.0. A value of 0.0 is
    −inf dB (total silence). If you have a dB value, convert it first:
        linear_gain = 10 ** (db_value / 20)
    e.g. -6 dB → 10 ** (-6/20) ≈ 0.501, not 0.0.
    """
    if is_fx_param:
        if not 0.0 <= value <= 1.0:
            raise ReaperMCPError(
                ErrorCode.VALUE_OUT_OF_RANGE,
                f"point[{index}]: FX param envelope value must be 0.0-1.0 normalized "
                f"(same as setup_fx_chain's params/params_by_index), got {value!r}",
            )
    elif envelope_name in _GAIN_ENVELOPES:
        if value < 0:
            raise ReaperMCPError(
                ErrorCode.VALUE_OUT_OF_RANGE,
                f"point[{index}]: {envelope_name} envelope value must be linear gain "
                f"(>= 0, 1.0 = unity/0dB) — got {value!r}, which looks like a raw dB "
                f"value. Convert first: value = 10 ** (db / 20). "
                f"Do NOT clamp negative dB to 0.0 — that is silence (−inf dB).",
            )
    elif envelope_name in _PAN_ENVELOPES:
        if not -1.0 <= value <= 1.0:
            raise ReaperMCPError(
                ErrorCode.VALUE_OUT_OF_RANGE,
                f"point[{index}]: Pan envelope value must be -1.0 to 1.0, got {value!r}",
            )
    elif envelope_name == "Mute":
        if value not in (0.0, 1.0):
            raise ReaperMCPError(
                ErrorCode.VALUE_OUT_OF_RANGE,
                f"point[{index}]: Mute envelope value must be 0.0 or 1.0, got {value!r}",
            )


def _validate_gain_batch(pts: list, envelope_name: str) -> None:
    """Reject an all-zero batch on a dB-based envelope (Volume).

    A single zero-value point is legal (fade to silence). An entire batch of
    2+ points all at 0.0 is −inf dB everywhere — almost always a model
    unit-conversion failure where negative dB values were clamped to 0.0
    instead of converted with 10 ** (db / 20).

    Width isn't checked here even though it shares _GAIN_ENVELOPES for its
    per-point >= 0 rule: Width isn't dB-based, so there's no equivalent
    conversion mistake to catch, and an all-zero Width batch (collapsed to
    mono) is a perfectly ordinary intentional request, not silence.
    """
    if envelope_name not in _DB_ENVELOPES:
        return
    if len(pts) > 1 and all(pt.get("value", 1.0) == 0.0 for pt in pts):
        raise ReaperMCPError(
            ErrorCode.VALUE_OUT_OF_RANGE,
            f"All {len(pts)} points have value=0.0 on a {envelope_name} envelope, "
            f"which is \u2212inf dB (total silence). This almost certainly means dB "
            f"values were clamped to 0 instead of converted. "
            f"Fix: value = 10 ** (db / 20)  \u2014 e.g. -6 dB \u2192 0.501, 0 dB \u2192 1.0. "
            f"Individual zero-value points are allowed (fades); a uniform-zero "
            f"batch is not.",
        )


def register(mcp: FastMCP):
    from reaper_mcp.main import client

    @mcp.tool()
    async def envelope_get_points(
        track_index: int,
        envelope_name: str = "Volume",
        fx_index: int = -1,
        param_index: int = -1,
        max_results: int = 2000,
    ) -> dict:
        """Read automation points from a track or FX parameter envelope.

        Track envelopes: "Volume", "Pan", "Mute", "Width", "Volume (Pre-FX)",
        "Pan (Pre-FX)", "Width (Pre-FX)".

        For FX param envelopes: pass `fx_index` and `param_index` (get these
        from `fx_get_params`). `envelope_name` is ignored when FX param is set.

        Values come back in the same units envelope_add_points takes (Volume
        as linear gain, 1.0 = 0 dB; Pan -1.0 left to +1.0 right), converted
        from REAPER's internal envelope scale. They are the envelope's own
        values: in REAPER's default Trim/Read mode they combine with the
        track's fader and pan knob.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            envelope_name: Named track envelope (ignored if fx_index+param_index set).
            fx_index: FX slot index, -1 to target track envelope instead.
            param_index: FX parameter index, -1 to target track envelope instead.
            max_results: Cap on returned points (default 2000, prevents context blow-up).
        """
        _check_track_index(track_index)
        if max_results <= 0 or max_results > 20000:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "max_results must be 1-20000")
        if fx_index < 0 and envelope_name not in _TRACK_ENVELOPE_NAMES:
            raise ReaperMCPError(
                ErrorCode.INVALID_PARAMETER,
                f"envelope_name must be one of {sorted(_TRACK_ENVELOPE_NAMES)}",
            )
        params = {"track_index": track_index, "envelope_name": envelope_name,
                  "max_results": max_results}
        if fx_index >= 0 and param_index >= 0:
            params["fx_index"] = fx_index
            params["param_index"] = param_index
        return await client.execute("envelope_get_points", **params)

    @mcp.tool()
    async def envelope_add_points(
        track_index: int,
        points: str,
        envelope_name: str = "Volume",
        fx_index: int = -1,
        param_index: int = -1,
        create: bool = True,
    ) -> dict:
        """Batch-insert automation points into an envelope.

        Point shape codes: 0=linear, 1=square, 2=slow start/end, 3=fast start,
        4=fast end, 5=bezier. Tension -1 to +1 for curve skew.

        Value units:
          - Volume track env: linear gain where 1.0 = unity (0 dB), 2.0 ≈ +6 dB,
                              0.5 ≈ -6 dB. Use 10**(db/20) to convert from dB.
                              WARNING: 0.0 = −inf dB (total silence). NEVER clamp a
                              negative dB value to 0.0 — convert it instead:
                              value = 10 ** (db / 20)  # e.g. -6 dB → 0.501
          - Pan: -1.0 (hard left) to +1.0 (hard right).
          - Mute: 0.0 or 1.0.
          - FX params: 0.0-1.0 normalized (same as setup_fx_chain's params/params_by_index).

        Volume and Pan points combine with the track's fader and pan knob
        (REAPER's default Trim/Read automation mode). They are not absolute:
        with the knob at -0.5, a Pan point of 0.0 still plays at -0.5. Set
        the fader to 0 dB and the knob to centre first if the envelope
        should define the whole level or position.

        The call is one undo step, including the envelope's creation.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            points: JSON array of `{"time":s, "value":v, "shape":0, "tension":0}`.
            envelope_name: Track envelope name (ignored with FX param).
            fx_index / param_index: Target FX param envelope (-1 for track env).
            create: If the envelope doesn't exist yet, create it (default True).
                    Creating keeps the track's fader, pan, width and track
                    selection as they were.
        """
        _check_track_index(track_index)
        try:
            pts = json.loads(points)
        except (json.JSONDecodeError, TypeError) as e:
            raise ReaperMCPError(ErrorCode.INVALID_PARAMETER, f"points must be JSON array: {e}")
        if not isinstance(pts, list) or not pts:
            raise ReaperMCPError(ErrorCode.INVALID_PARAMETER, "points must be non-empty array")
        if len(pts) > MAX_ENVELOPE_POINTS_PER_CALL:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE,
                                 f"too many points: {len(pts)} (max {MAX_ENVELOPE_POINTS_PER_CALL} per call)")
        is_fx_param = fx_index >= 0 and param_index >= 0
        for i, pt in enumerate(pts):
            if not isinstance(pt, dict) or "time" not in pt or "value" not in pt:
                raise ReaperMCPError(
                    ErrorCode.INVALID_PARAMETER,
                    f"point[{i}] must be object with 'time' and 'value' keys",
                )
            _validate_envelope_value(pt["value"], envelope_name, is_fx_param, i)

        if not is_fx_param:
            _validate_gain_batch(pts, envelope_name)

        payload = {
            "track_index": track_index,
            "envelope_name": envelope_name,
            "points": points,  # pass through as JSON string — Lua will decode
            "create": create,
        }
        if fx_index >= 0 and param_index >= 0:
            payload["fx_index"] = fx_index
            payload["param_index"] = param_index
        return await client.execute("envelope_add_points", **payload)

    @mcp.tool()
    async def envelope_clear_range(
        track_index: int,
        start_time: float,
        end_time: float,
        envelope_name: str = "Volume",
        fx_index: int = -1,
        param_index: int = -1,
    ) -> dict:
        """Delete all envelope points in a time range.

        Args:
            track_index: 0-based track index, or -1 for the master track.
            start_time: Range start in seconds (>= 0).
            end_time: Range end in seconds (> start_time).
            envelope_name: Track envelope name.
            fx_index / param_index: Target FX param envelope (-1 for track env).
        """
        _check_track_index(track_index)
        if start_time < 0:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, "start_time must be >= 0")
        if end_time <= start_time:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE,
                                 "end_time must be > start_time")
        payload = {
            "track_index": track_index,
            "envelope_name": envelope_name,
            "start_time": start_time,
            "end_time": end_time,
        }
        if fx_index >= 0 and param_index >= 0:
            payload["fx_index"] = fx_index
            payload["param_index"] = param_index
        return await client.execute("envelope_clear_range", **payload)
