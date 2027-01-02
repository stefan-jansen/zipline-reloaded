from collections import OrderedDict
import math

import numpy as np
import pandas as pd
import pytest

from zipline.assets import Equity, ExchangeInfo, Future
from zipline.finance._finance_ext import (
    PositionStats,
    calculate_position_tracker_stats,
    minute_annual_volatility,
    update_position_last_sale_prices,
)
from zipline.finance.position import Position


def _reference_minute_annual_volatility(date_labels, minute_returns, daily_returns):
    """Two-pass exact reference matching the historical algorithm."""
    n = len(minute_returns)
    if n == 0:
        return np.empty(0, dtype=np.float64)

    out = np.empty(n, dtype=np.float64)
    previous_date = int(date_labels[0])
    day_ix = 0
    todays_prod = 1.0
    ann = math.sqrt(252.0)

    for ix in range(n):
        date = int(date_labels[ix])
        r = float(minute_returns[ix])
        if date != previous_date:
            previous_date = date
            day_ix += 1
            todays_prod = 1.0

        if day_ix < 1:
            out[ix] = np.nan
        else:
            todays_prod *= 1.0 + r
            curr = todays_prod - 1.0
            old = daily_returns[:day_ix]
            mean = (float(np.sum(old)) + curr) / (day_ix + 1)
            diff_curr = curr - mean
            diff_old = old - mean
            variance = (diff_curr * diff_curr + float(np.dot(diff_old, diff_old))) / (
                day_ix
            )
            out[ix] = math.sqrt(variance) * ann

    return out


def _make_positions(specs):
    """Build an OrderedDict of Positions from (asset, amount, price) tuples."""
    positions = OrderedDict()
    for asset, amount, price in specs:
        positions[asset] = Position(
            asset,
            amount=amount,
            cost_basis=price,
            last_sale_price=price,
        )
    return positions


def _make_equity(sid):
    return Equity(sid, exchange_info=ExchangeInfo("NYSE", "NYSE", "US"))


def _make_future(sid, multiplier=50.0):
    return Future(
        sid,
        exchange_info=ExchangeInfo("CME", "CME", "US"),
        multiplier=multiplier,
    )


class TestMinuteAnnualVolatility:
    def test_empty_input(self):
        out = minute_annual_volatility(
            np.array([], dtype=np.int64),
            np.array([], dtype=np.float64),
            np.array([], dtype=np.float64),
        )
        assert out.dtype == np.float64
        assert out.shape == (0,)

    def test_single_day_all_nan_even_with_empty_daily_returns(self):
        dates = np.full(10, 100, dtype=np.int64)
        min_ret = np.full(10, 0.001, dtype=np.float64)
        daily_ret = np.array([], dtype=np.float64)

        out = minute_annual_volatility(dates, min_ret, daily_ret)
        assert out.shape == (10,)
        assert np.all(np.isnan(out))

    def test_mismatched_lengths_raises(self):
        with pytest.raises(ValueError, match="same length"):
            minute_annual_volatility(
                np.array([1, 1, 2], dtype=np.int64),
                np.array([0.01, 0.02], dtype=np.float64),
                np.array([0.01], dtype=np.float64),
            )

    def test_short_daily_returns_raises_index_error(self):
        with pytest.raises(IndexError):
            minute_annual_volatility(
                np.array([1, 2, 3], dtype=np.int64),
                np.array([0.01, 0.02, 0.03], dtype=np.float64),
                np.array([0.01], dtype=np.float64),
            )

    @pytest.mark.parametrize(
        "daily_returns, mins_per_day",
        [
            (np.array([0.01, -0.02, 0.005, -0.015, 0.003]), 7),
            (np.zeros(20), 5),
            (np.full(20, 0.005), 5),
            (1e6 + np.linspace(-0.002, 0.002, 30), 4),
            (1e9 + np.linspace(-0.001, 0.001, 15), 4),
            (np.array([1e8] + [0.001, -0.002] * 10), 6),
            (np.array([0.0, 1e8] + [0.001, -0.002] * 10), 6),
            (np.array([1e-4 if i % 2 == 0 else -1e-4 for i in range(40)]), 3),
            (np.linspace(0.0, 0.5, 25), 5),
        ],
    )
    def test_matches_two_pass_reference(self, daily_returns, mins_per_day):
        rng = np.random.default_rng(12345)
        n_days = len(daily_returns)
        date_labels = np.repeat(
            np.arange(n_days, dtype=np.int64) * 86_400_000_000_000,
            mins_per_day,
        )
        minute_returns = (
            np.repeat(daily_returns / mins_per_day, mins_per_day)
            + rng.normal(0.0, 1e-5, size=n_days * mins_per_day)
        ).astype(np.float64)

        got = minute_annual_volatility(date_labels, minute_returns, daily_returns)
        expected = _reference_minute_annual_volatility(
            date_labels, minute_returns, daily_returns
        )

        np.testing.assert_allclose(got, expected, rtol=1e-7, atol=1e-12)

    def test_random_fuzz_varying_day_lengths(self):
        rng = np.random.default_rng(2027)
        lengths = rng.integers(1, 15, size=60)
        date_labels = np.concatenate(
            [np.full(length, i, dtype=np.int64) for i, length in enumerate(lengths)]
        )
        daily_returns = rng.normal(0.0004, 0.015, size=60).astype(np.float64)
        minute_returns = rng.normal(0.0, 0.002, size=len(date_labels)).astype(
            np.float64
        )

        got = minute_annual_volatility(date_labels, minute_returns, daily_returns)
        expected = _reference_minute_annual_volatility(
            date_labels, minute_returns, daily_returns
        )
        np.testing.assert_allclose(got, expected, rtol=1e-13, atol=1e-15)

    def test_constant_zero_returns_exact_zero(self):
        n_days = 10
        mins = 4
        dates = np.repeat(np.arange(n_days, dtype=np.int64), mins)
        min_ret = np.zeros(n_days * mins, dtype=np.float64)
        daily_ret = np.zeros(n_days, dtype=np.float64)

        out = minute_annual_volatility(dates, min_ret, daily_ret)
        assert np.all(np.isnan(out[:mins]))
        rest = out[mins:]
        assert np.all(rest == 0.0)
        # Ensure +0.0 rather than -0.0
        assert np.all(np.signbit(rest) == False)  # noqa: E712

    def test_nan_propagation_and_intraday_recovery(self):
        # Day 0: NaN; Day 1: ok (but daily[0] is NaN -> NaN); Day 2: daily[1] ok;
        # Day 3: intraday NaN in middle, Day 4 recovers cleanly.
        dates = np.array([1, 1, 2, 2, 3, 3, 3, 4, 4], dtype=np.int64)
        min_ret = np.array(
            [0.001, 0.002, 0.001, 0.001, 0.001, np.nan, 0.001, 0.002, 0.003],
            dtype=np.float64,
        )
        daily_ret = np.array([0.003, 0.002, 0.001, 0.005], dtype=np.float64)

        got = minute_annual_volatility(dates, min_ret, daily_ret)
        expected = _reference_minute_annual_volatility(dates, min_ret, daily_ret)
        np.testing.assert_allclose(
            got, expected, rtol=1e-13, atol=1e-15, equal_nan=True
        )
        # Day 4 must recover after intraday NaN on Day 3
        assert np.all(np.isfinite(got[7:]))

        # NaN in daily_returns[2] poisons day >= 4 but not day 1..2
        daily_ret_nan = np.array([0.003, 0.002, np.nan, 0.005], dtype=np.float64)
        min_ret_ok = np.array(
            [0.001, 0.002, 0.001, 0.001, 0.001, 0.0, 0.001, 0.002, 0.003],
            dtype=np.float64,
        )
        got2 = minute_annual_volatility(dates, min_ret_ok, daily_ret_nan)
        exp2 = _reference_minute_annual_volatility(dates, min_ret_ok, daily_ret_nan)
        np.testing.assert_allclose(got2, exp2, rtol=1e-13, atol=1e-15, equal_nan=True)
        assert np.all(np.isfinite(got2[2:7]))
        assert np.all(np.isnan(got2[7:]))

    def test_non_contiguous_inputs(self):
        n_days = 12
        mins = 5
        dates_base = np.repeat(np.arange(n_days, dtype=np.int64), mins * 2)
        min_base = np.linspace(-0.001, 0.001, n_days * mins * 2).astype(np.float64)
        daily_base = np.linspace(-0.01, 0.01, n_days * 2).astype(np.float64)

        dates = dates_base[::2]
        min_ret = min_base[::2]
        daily_ret = daily_base[::2]
        assert not dates.flags.c_contiguous
        assert not min_ret.flags.c_contiguous
        assert not daily_ret.flags.c_contiguous

        got = minute_annual_volatility(dates, min_ret, daily_ret)
        expected = _reference_minute_annual_volatility(dates, min_ret, daily_ret)
        np.testing.assert_allclose(got, expected, rtol=1e-13, atol=1e-15)


class TestPositionStatsAndTracker:
    def test_empty_positions(self):
        stats = PositionStats.new()
        calculate_position_tracker_stats(OrderedDict(), stats)

        assert stats.long_value == 0.0
        assert stats.short_value == 0.0
        assert stats.net_value == 0.0
        assert stats.gross_value == 0.0
        assert stats.long_exposure == 0.0
        assert stats.short_exposure == 0.0
        assert stats.net_exposure == 0.0
        assert stats.gross_exposure == 0.0
        assert stats.longs_count == 0
        assert stats.shorts_count == 0
        assert len(stats.position_exposure_array) == 0
        assert len(stats.position_exposure_series) == 0

        fresh = PositionStats.new()
        assert len(fresh.position_exposure_series) == 0
        assert fresh.position_exposure_series is fresh.position_exposure_series
        with pytest.raises(AttributeError):
            fresh.position_exposure_series = pd.Series(dtype=float)

    def test_mixed_equity_and_future_stats(self):
        e1 = _make_equity(1)
        e2 = _make_equity(2)
        e3 = _make_equity(3)
        f1 = _make_future(4, multiplier=50.0)
        f2 = _make_future(5, multiplier=10.0)

        positions = _make_positions(
            [
                (e1, 100, 10.0),  # long eq: exposure=1000, value=1000
                (e2, -50, 12.0),  # short eq: exposure=-600, value=-600
                (e3, 0, 25.0),  # zero exposure: neither long nor short
                (f1, 2, 100.0),  # long fut: exposure=10000, value=0
                (f2, -3, 20.0),  # short fut: exposure=-600, value=0
            ]
        )
        stats = PositionStats.new()
        calculate_position_tracker_stats(positions, stats)

        assert stats.longs_count == 2
        assert stats.shorts_count == 2
        assert stats.long_value == 1000.0
        assert stats.short_value == -600.0
        assert stats.net_value == 400.0
        assert stats.gross_value == 1600.0
        assert stats.long_exposure == 11000.0
        assert stats.short_exposure == -1200.0
        assert stats.net_exposure == 9800.0
        assert stats.gross_exposure == 12200.0

        expected_arr = np.array([1000.0, -600.0, 0.0, 10000.0, -600.0])
        np.testing.assert_array_equal(stats.position_exposure_array, expected_arr)
        assert list(stats.position_exposure_series.index) == [1, 2, 3, 4, 5]
        np.testing.assert_array_equal(
            stats.position_exposure_series.values, expected_arr
        )

    def test_buffer_grow_shrink_and_steady_state_reuse(self):
        e1, e2, e3, e4, e5 = (_make_equity(i) for i in range(1, 6))
        stats = PositionStats.new()

        # Grow: 0 -> 2
        calculate_position_tracker_stats(
            _make_positions([(e1, 10, 5.0), (e2, -20, 3.0)]), stats
        )
        arr_2 = stats.position_exposure_array
        assert stats.net_value == -10.0
        assert list(stats.position_exposure_series.index) == [1, 2]

        # Steady state: 2 -> 2 with changed sids and prices (same underlying buffer)
        calculate_position_tracker_stats(
            _make_positions([(e3, 40, 2.0), (e4, -10, 7.0)]), stats
        )
        assert stats.position_exposure_array is arr_2
        assert np.shares_memory(
            stats.position_exposure_array, stats.position_exposure_series.values
        )
        assert list(stats.position_exposure_series.index) == [3, 4]
        np.testing.assert_array_equal(
            stats.position_exposure_series.values, np.array([80.0, -70.0])
        )

        # Repeated read without recompute returns cached Series
        s_first = stats.position_exposure_series
        assert stats.position_exposure_series is s_first

        # Grow: 2 -> 5 (reallocates)
        calculate_position_tracker_stats(
            _make_positions(
                [
                    (e1, 1, 10.0),
                    (e2, 2, 10.0),
                    (e3, 3, 10.0),
                    (e4, 4, 10.0),
                    (e5, 5, 10.0),
                ]
            ),
            stats,
        )
        assert stats.position_exposure_array is not arr_2
        assert len(stats.position_exposure_array) == 5
        assert stats.net_value == 150.0

        # Shrink: 5 -> 2 (keeps capacity)
        calculate_position_tracker_stats(
            _make_positions([(e5, 10, 4.0), (e1, -5, 6.0)]), stats
        )
        assert len(stats.position_exposure_array) == 2
        assert len(stats.position_exposure_series) == 2
        assert list(stats.position_exposure_series.index) == [5, 1]
        assert stats.net_value == 10.0

        # Shrink to 0 -> re-grow within capacity (4 <= 5)
        calculate_position_tracker_stats(OrderedDict(), stats)
        assert len(stats.position_exposure_array) == 0
        assert len(stats.position_exposure_series) == 0

        calculate_position_tracker_stats(
            _make_positions([(e1, 1, 1.0), (e2, 1, 2.0), (e3, 1, 3.0), (e4, 1, 4.0)]),
            stats,
        )
        assert len(stats.position_exposure_array) == 4
        assert list(stats.position_exposure_series.index) == [1, 2, 3, 4]
        assert stats.net_value == 10.0

    @pytest.mark.parametrize("copy_on_write", [False, True])
    def test_copy_on_write_and_index_lookup_after_sid_change(self, copy_on_write):
        e1, e2 = _make_equity(10), _make_equity(20)
        stats = PositionStats.new()

        with pd.option_context("mode.copy_on_write", copy_on_write):
            calculate_position_tracker_stats(
                _make_positions([(e1, 10, 5.0), (e2, 20, 5.0)]), stats
            )
            s1 = stats.position_exposure_series
            # Trigger pandas index engine cache on bar 1
            assert s1.loc[10] == 50.0
            assert s1.loc[20] == 100.0

            # Bar 2: same count (2), completely different sids
            e3, e4 = _make_equity(30), _make_equity(40)
            calculate_position_tracker_stats(
                _make_positions([(e3, 5, 2.0), (e4, -3, 4.0)]), stats
            )
            s2 = stats.position_exposure_series
            assert s2.loc[30] == 10.0
            assert s2.loc[40] == -12.0
            assert 10 not in s2.index
            assert s2.to_dict() == {30: 10.0, 40: -12.0}

    def test_update_position_last_sale_prices(self):
        e1, e2 = _make_equity(1), _make_equity(2)
        dt1 = pd.Timestamp("2020-01-02", tz="UTC")
        dt2 = pd.Timestamp("2020-01-03", tz="UTC")
        positions = _make_positions([(e1, 10, 5.0), (e2, 10, 6.0)])
        positions[e1].last_sale_date = dt1
        positions[e2].last_sale_date = dt1

        prices = {e1: 11.5, e2: float("nan")}
        update_position_last_sale_prices(positions, prices.__getitem__, dt2)

        assert positions[e1].last_sale_price == 11.5
        assert positions[e1].last_sale_date == dt2
        assert positions[e2].last_sale_price == 6.0
        assert positions[e2].last_sale_date == dt1
