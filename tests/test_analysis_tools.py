"""Tests for reaper_mcp/tools/analysis_tools.py's edit-oriented QC detectors
and true-peak measurement.

Synthetic signals only. Skipped entirely if numpy isn't installed (matches
this module's own optional numpy/soundfile/pyloudnorm/scipy dependency).
"""

import asyncio

import pytest
from mcp.server.fastmcp import FastMCP

np = pytest.importorskip("numpy")

from reaper_mcp.tools import analysis_tools
from reaper_mcp.tools.analysis_tools import (
    _peak_db,
    _true_peak_db,
    _find_silence_candidates,
    _find_peak_candidates,
    _clamp_region,
    _truncate_candidates,
)


class TestFindSilenceCandidates:
    def test_no_silence_in_loud_signal(self):
        sr = 44100
        mono = np.full(sr, 0.5, dtype=np.float64)
        candidates = _find_silence_candidates(mono, sr, threshold_db=-40.0, min_duration=0.3)
        assert candidates == []

    def test_finds_injected_silence_span(self):
        sr = 44100
        mono = np.full(sr * 2, 0.5, dtype=np.float64)
        start_sample = sr * 1
        end_sample = start_sample + int(sr * 0.5)
        mono[start_sample:end_sample] = 0.0001
        candidates = _find_silence_candidates(mono, sr, threshold_db=-40.0, min_duration=0.3)
        assert len(candidates) == 1
        assert candidates[0]["start_sec"] == pytest.approx(1.0, abs=0.01)
        assert candidates[0]["duration_sec"] == pytest.approx(0.5, abs=0.01)

    def test_short_silence_below_min_duration_not_flagged(self):
        sr = 44100
        mono = np.full(sr, 0.5, dtype=np.float64)
        mono[1000:1000 + int(sr * 0.1)] = 0.0
        candidates = _find_silence_candidates(mono, sr, threshold_db=-40.0, min_duration=0.3)
        assert candidates == []

    def test_all_silent_file_flagged_as_one_span(self):
        sr = 44100
        mono = np.zeros(sr, dtype=np.float64)
        candidates = _find_silence_candidates(mono, sr, threshold_db=-40.0, min_duration=0.3)
        assert len(candidates) == 1
        assert candidates[0]["duration_sec"] == pytest.approx(1.0, abs=0.01)

    def test_empty_array_returns_no_candidates(self):
        candidates = _find_silence_candidates(np.array([]), 44100, threshold_db=-40.0, min_duration=0.3)
        assert candidates == []


class TestFindPeakCandidates:
    def test_no_candidates_in_silence(self):
        sr = 44100
        mono = np.zeros(sr, dtype=np.float64)
        candidates = _find_peak_candidates(mono, sr, sensitivity=3.0)
        assert candidates == []

    def test_no_candidates_in_steady_tone(self):
        sr = 44100
        t = np.arange(sr) / sr
        mono = 0.5 * np.sin(2 * np.pi * 440 * t)
        candidates = _find_peak_candidates(mono, sr, sensitivity=3.0)
        assert candidates == []

    def test_finds_injected_spike_against_quiet_baseline(self):
        sr = 44100
        rng = np.random.default_rng(42)
        mono = rng.normal(0, 1e-5, sr).astype(np.float64)
        spike_idx = sr // 2
        mono[spike_idx:spike_idx + 5] = 0.5
        candidates = _find_peak_candidates(mono, sr, sensitivity=3.0)
        assert len(candidates) == 1
        assert candidates[0]["time_sec"] == pytest.approx(spike_idx / sr, abs=0.001)
        assert candidates[0]["magnitude_db"] is not None
        assert candidates[0]["magnitude_db"] > -10.0

    def test_empty_array_returns_no_candidates(self):
        candidates = _find_peak_candidates(np.array([]), 44100, sensitivity=3.0)
        assert candidates == []

    def test_higher_sensitivity_finds_fewer_candidates(self):
        sr = 44100
        rng = np.random.default_rng(7)
        mono = rng.normal(0, 1e-4, sr).astype(np.float64)
        bump_idx = sr // 2
        mono[bump_idx:bump_idx + 5] = 0.01
        low_sensitivity = _find_peak_candidates(mono, sr, sensitivity=1.0)
        high_sensitivity = _find_peak_candidates(mono, sr, sensitivity=50.0)
        assert len(low_sensitivity) >= len(high_sensitivity)

    def test_busy_percussive_signal_can_produce_hundreds_of_candidates(self):
        """The scenario the truncation cap exists for: a busy mix (regular
        transients throughout, e.g. hi-hats) triggers one candidate per hit
        with nothing to cap the total — confirms the underlying detector is
        genuinely unbounded, not just theoretically so."""
        sr = 44100
        duration_sec = 30
        rng = np.random.default_rng(1)
        mono = rng.normal(0, 1e-5, sr * duration_sec).astype(np.float64)
        # A transient every 1/8 second — 8 hits/sec, 30s = 240 candidates.
        hit_every = int(sr * 0.125)
        for start in range(0, len(mono) - 5, hit_every):
            mono[start:start + 5] = 0.5
        candidates = _find_peak_candidates(mono, sr, sensitivity=3.0)
        assert len(candidates) > 200  # comfortably over MAX_ANALYSIS_CANDIDATES (300) territory


def _quarter_rate_tone(length, amplitude=0.5):
    """A tone whose samples all miss its crests, by at least 0.69 dB.

    At a quarter of the sample rate with a 22.5 degree offset, 2x
    oversampling misses them too; it takes 4x. Faded in and out so the ends
    add no overshoot of their own.
    """
    n = np.arange(length)
    return amplitude * np.hanning(length) * np.sin(np.pi / 2 * n + np.pi / 8)


@pytest.mark.skipif(not analysis_tools._AVAILABLE, reason="needs the analysis extra")
class TestTruePeak:
    SR = 44100
    EXPECTED = -6.02  # amplitude 0.5

    def test_finds_peaks_between_samples(self):
        tone = _quarter_rate_tone(self.SR)
        assert _peak_db(tone) == pytest.approx(self.EXPECTED - 0.69, abs=0.01)
        assert _true_peak_db(tone) == pytest.approx(self.EXPECTED, abs=0.05)

    def test_hard_panned_peak_is_not_averaged_away(self):
        tone = _quarter_rate_tone(self.SR)
        stereo = np.column_stack([np.zeros_like(tone), tone])
        assert _true_peak_db(stereo) == pytest.approx(self.EXPECTED, abs=0.05)

    def test_opposite_polarity_channels_do_not_cancel(self):
        tone = _quarter_rate_tone(self.SR)
        assert _true_peak_db(np.column_stack([tone, -tone])) == pytest.approx(self.EXPECTED, abs=0.05)

    def test_negative_going_peak(self):
        assert _true_peak_db(-0.5 * np.hanning(101)) == pytest.approx(self.EXPECTED, abs=0.05)

    def test_never_reads_below_the_sample_peak(self):
        noise = np.random.default_rng(3).uniform(-0.9, 0.9, self.SR)
        assert _true_peak_db(noise) >= _peak_db(noise)

    @pytest.mark.parametrize("offset", [-1, 0, 1])
    def test_same_result_when_the_peak_straddles_two_blocks(self, monkeypatch, offset):
        tone = _quarter_rate_tone(self.SR)
        whole = _true_peak_db(tone)
        monkeypatch.setattr(analysis_tools, "_TRUE_PEAK_BLOCK", self.SR // 2 + offset)
        assert _true_peak_db(tone) == pytest.approx(whole, abs=1e-4)

    @pytest.mark.parametrize("center", [100, 1900, 43500])
    def test_every_part_of_every_block_is_measured(self, monkeypatch, center):
        monkeypatch.setattr(analysis_tools, "_TRUE_PEAK_BLOCK", 1000)
        samples = np.zeros(self.SR)
        samples[center - 100:center + 100] = _quarter_rate_tone(200)
        assert _true_peak_db(samples) == pytest.approx(self.EXPECTED, abs=0.05)

    def test_silence_and_empty_input(self):
        assert _true_peak_db(np.zeros((100, 2))) == -float("inf")
        assert _true_peak_db(np.array([])) == -float("inf")

    def _analyze_loudness(self, tmp_path, samples):
        import soundfile as sf
        wav = tmp_path / "mix.wav"
        sf.write(wav, samples, self.SR, subtype="FLOAT")
        mcp = FastMCP("t")
        analysis_tools.register(mcp)
        return asyncio.run(mcp._tool_manager._tools["analyze_loudness"].fn(str(wav)))

    @pytest.mark.parametrize("bad_sample", [np.nan, np.inf])
    def test_analyze_loudness_gives_no_reading_for_a_corrupt_file(self, monkeypatch, tmp_path, bad_sample):
        # LUFS stays finite here, so the silent-file early return doesn't
        # apply. The other blocks are clean: their peak must not be reported
        # as if it were the whole file's.
        monkeypatch.setattr(analysis_tools, "_TRUE_PEAK_BLOCK", self.SR)
        tone = np.tile(_quarter_rate_tone(self.SR), 4)
        tone[3 * self.SR + 100] = bad_sample
        result = self._analyze_loudness(tmp_path, tone)
        assert result["integrated_lufs"] is not None
        assert result["true_peak_db"] is None

    def test_analyze_loudness_reports_it(self, tmp_path):
        tone = _quarter_rate_tone(self.SR)
        result = self._analyze_loudness(tmp_path, np.column_stack([tone, np.zeros_like(tone)]))

        assert result["true_peak_db"] == pytest.approx(self.EXPECTED, abs=0.05)
        mono = tone / 2
        rms_db = 20 * np.log10(np.sqrt(np.mean(mono ** 2)))
        assert result["rms_db"] == pytest.approx(rms_db, abs=0.01)
        assert result["crest_factor_db"] == pytest.approx(_peak_db(mono) - rms_db, abs=0.01)


class TestTruncateCandidates:
    def test_under_cap_returns_unchanged_not_truncated(self):
        items = [{"i": i} for i in range(5)]
        result, truncated = _truncate_candidates(items, max_n=10)
        assert result == items
        assert truncated is False

    def test_exactly_at_cap_not_truncated(self):
        items = [{"i": i} for i in range(10)]
        result, truncated = _truncate_candidates(items, max_n=10)
        assert result == items
        assert truncated is False

    def test_over_cap_truncated_and_sliced(self):
        items = [{"i": i} for i in range(15)]
        result, truncated = _truncate_candidates(items, max_n=10)
        assert len(result) == 10
        assert truncated is True
        assert result == items[:10]  # keeps the first N, not a random subset

    def test_empty_list_not_truncated(self):
        result, truncated = _truncate_candidates([], max_n=10)
        assert result == []
        assert truncated is False


class TestClampRegion:
    def test_region_within_bounds_unchanged(self):
        assert _clamp_region(2.0, 5.0, 10.0) == (2.0, 5.0)

    def test_end_past_file_duration_clamped(self):
        assert _clamp_region(8.0, 15.0, 10.0) == (8.0, 10.0)

    def test_start_negative_clamped_to_zero(self):
        assert _clamp_region(-3.0, 5.0, 10.0) == (0.0, 5.0)

    def test_region_entirely_past_end_clamps_to_zero_length(self):
        assert _clamp_region(12.0, 15.0, 10.0) == (10.0, 10.0)

    def test_swapped_bounds_after_clamping_get_reordered(self):
        assert _clamp_region(6.0, 3.0, 10.0) == (3.0, 6.0)
