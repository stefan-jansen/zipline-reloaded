import bcolz
import numpy as np
import pandas as pd
import pytest

from zipline.data._equities import _compute_row_slices, _read_bcolz_data


def _reference_compute_row_slices(
    starts_abs, ends_abs, starts_cal, query_start, query_end, requested_assets
):
    n = len(requested_assets)
    first_row = np.full(n, -1, dtype=np.intp)
    last_row = np.full(n, -1, dtype=np.intp)
    offset = np.full(n, -1, dtype=np.intp)
    any_hits = False

    for i, asset in enumerate(requested_assets):
        a = int(asset)
        if a not in starts_abs:
            continue
        any_hits = True
        sd = starts_abs[a]
        ed = ends_abs[a]
        sc = starts_cal[a]
        ec = sc + (ed - sd)
        first_row[i] = sd + max(0, query_start - sc)
        last_row[i] = ed - max(0, ec - query_end)
        offset[i] = max(0, sc - query_start)

    if not any_hits:
        raise ValueError("At least one valid asset id is required.")

    return first_row, last_row, offset


def _reference_read_bcolz_data(
    table, shape, columns, first_rows, last_rows, offsets, read_all
):
    ndays, nassets = shape
    results = []
    for col in columns:
        outbuf = np.zeros(shape, dtype=np.uint32)
        if read_all:
            raw = table[col][:]
            for asset in range(nassets):
                fr = first_rows[asset]
                if fr == -1:
                    continue
                lr = last_rows[asset]
                off = offsets[asset]
                if fr <= lr:
                    outbuf[off : off + (lr + 1 - fr), asset] = raw[fr : lr + 1]
        else:
            ca = table[col]
            for asset in range(nassets):
                fr = first_rows[asset]
                if fr == -1:
                    continue
                lr = last_rows[asset]
                off = offsets[asset]
                if fr <= lr:
                    outbuf[off : off + (lr + 1 - fr), asset] = ca[fr : lr + 1]

        if col in {"open", "high", "low", "close"}:
            where_nan = outbuf == 0
            out_f = outbuf.astype(np.float64) * 0.001
            out_f[where_nan] = np.nan
            results.append(out_f)
        else:
            results.append(outbuf)
    return results


def _assert_bit_exact(got_list, exp_list):
    assert len(got_list) == len(exp_list)
    for got, exp in zip(got_list, exp_list):
        assert got.shape == exp.shape
        assert got.dtype == exp.dtype
        if got.dtype == np.float64:
            np.testing.assert_array_equal(got.view(np.uint64), exp.view(np.uint64))
        else:
            np.testing.assert_array_equal(got, exp)


def _make_table(col_data):
    names = list(col_data.keys())
    carrays = [bcolz.carray(np.asarray(col_data[k], dtype=np.uint32)) for k in names]
    return bcolz.ctable(carrays, names=names)


class TestComputeRowSlices:
    @pytest.mark.parametrize(
        "container",
        [
            lambda sids: pd.Index(sids, dtype=np.int64),
            lambda sids: pd.Index(sids, dtype=np.int32),
            lambda sids: np.array(sids, dtype=np.int64),
            lambda sids: list(sids),
            lambda sids: [np.int64(s) for s in sids],
            lambda sids: pd.Index(sids, dtype=object),
        ],
    )
    def test_container_and_key_types_equivalence(self, container):
        starts_abs = {0: 0, 5: 10, 1000: 25}
        ends_abs = {0: 9, 5: 24, 1000: 34}
        starts_cal = {0: 2, 5: 0, 1000: 5}

        for np_keys in (False, True):
            sa = (
                {np.int64(k): np.int64(v) for k, v in starts_abs.items()}
                if np_keys
                else starts_abs
            )
            ea = (
                {np.int64(k): np.int64(v) for k, v in ends_abs.items()}
                if np_keys
                else ends_abs
            )
            sc = (
                {np.int64(k): np.int64(v) for k, v in starts_cal.items()}
                if np_keys
                else starts_cal
            )

            req = container([0, 5, 999, 1000, 2])
            got = _compute_row_slices(sa, ea, sc, 1, 7, req)
            exp = _reference_compute_row_slices(sa, ea, sc, 1, 7, req)
            for g, e in zip(got, exp):
                np.testing.assert_array_equal(g, e)
                assert g.dtype == np.intp

    def test_empty_and_all_unknown_raise_value_error(self):
        sa = {1: 0}
        ea = {1: 5}
        sc = {1: 0}

        with pytest.raises(ValueError, match="At least one valid asset id"):
            _compute_row_slices(sa, ea, sc, 0, 5, pd.Index([], dtype=np.int64))

        with pytest.raises(ValueError, match="At least one valid asset id"):
            _compute_row_slices(sa, ea, sc, 0, 5, pd.Index([2, 3, 4], dtype=np.int64))

    def test_missing_end_or_calendar_key_raises_key_error(self):
        with pytest.raises(KeyError):
            _compute_row_slices({1: 0}, {}, {1: 0}, 0, 5, pd.Index([1], dtype=np.int64))
        with pytest.raises(KeyError):
            _compute_row_slices({1: 0}, {1: 5}, {}, 0, 5, pd.Index([1], dtype=np.int64))

    def test_query_boundaries_and_empty_overlaps(self):
        # Asset lifetimes:
        #   sid 0: cal [0..9]   -> fully covers query [3..7]
        #   sid 1: cal [0..4]   -> ends during query [3..7]
        #   sid 2: cal [5..12]  -> starts during query [3..7]
        #   sid 3: cal [4..6]   -> strictly inside query [3..7]
        #   sid 4: cal [0..2]   -> ended before query [3..7] (empty overlap)
        #   sid 5: cal [8..12]  -> starts after query [3..7] (empty overlap)
        sa = {0: 0, 1: 10, 2: 15, 3: 23, 4: 29, 5: 32}
        ea = {0: 9, 1: 14, 2: 22, 3: 25, 4: 31, 5: 36}
        sc = {0: 0, 1: 0, 2: 5, 3: 4, 4: 0, 5: 8}
        req = pd.Index([0, 1, 2, 3, 4, 5, 999], dtype=np.int64)

        got = _compute_row_slices(sa, ea, sc, 3, 7, req)
        exp = _reference_compute_row_slices(sa, ea, sc, 3, 7, req)
        for g, e in zip(got, exp):
            np.testing.assert_array_equal(g, e)


class TestReadBcolzData:
    def test_incompatible_index_arrays_raises(self):
        table = _make_table({"open": [1000, 2000], "volume": [10, 20]})
        fr = np.array([0], dtype=np.intp)
        lr = np.array([0, 1], dtype=np.intp)
        off = np.array([0], dtype=np.intp)
        with pytest.raises(ValueError, match="Incompatible index arrays"):
            _read_bcolz_data(table, (1, 1), ["open"], fr, lr, off, True)

    @pytest.mark.parametrize("read_all", [True, False])
    def test_zero_dims_and_empty_columns(self, read_all):
        table = _make_table({"open": [1000, 2000], "volume": [10, 20]})
        empty_arr = np.array([], dtype=np.intp)

        res0 = _read_bcolz_data(
            table, (0, 0), ["open", "volume"], empty_arr, empty_arr, empty_arr, read_all
        )
        assert res0[0].shape == (0, 0) and res0[0].dtype == np.float64
        assert res0[1].shape == (0, 0) and res0[1].dtype == np.uint32

        res1 = _read_bcolz_data(
            table,
            (0, 1),
            ["open", "volume"],
            np.array([0], dtype=np.intp),
            np.array([1], dtype=np.intp),
            np.array([0], dtype=np.intp),
            read_all,
        )
        assert res1[0].shape == (0, 1) and res1[1].shape == (0, 1)

        res2 = _read_bcolz_data(
            table, (2, 0), ["open", "volume"], empty_arr, empty_arr, empty_arr, read_all
        )
        assert res2[0].shape == (2, 0) and res2[1].shape == (2, 0)

    @pytest.mark.parametrize("read_all", [True, False])
    def test_all_empty_ranges_fills_nan_and_zero(self, read_all):
        table = _make_table(
            {
                "open": [1000, 2000, 3000],
                "close": [0, 2500, 3500],
                "volume": [100, 200, 300],
            }
        )
        # Unknown (-1) and empty overlap (fr > lr)
        fr = np.array([-1, 2, 1], dtype=np.intp)
        lr = np.array([-1, 1, 0], dtype=np.intp)
        off = np.array([-1, 0, 0], dtype=np.intp)

        got = _read_bcolz_data(
            table, (3, 3), ["open", "close", "volume"], fr, lr, off, read_all
        )
        exp = _reference_read_bcolz_data(
            table, (3, 3), ["open", "close", "volume"], fr, lr, off, read_all
        )
        _assert_bit_exact(got, exp)

    @pytest.mark.parametrize("read_all", [True, False])
    def test_single_valid_asset_among_unknown_and_empty(self, read_all):
        table = _make_table(
            {
                "open": [1000, 0, 3250, 4000, 5000],
                "high": [1100, 2200, 0, 4100, 5100],
                "low": [900, 1800, 3100, 3900, 0],
                "close": [1050, 2050, 3200, 0, 5050],
                "volume": [0, 50, 75, 100, 125],
            }
        )
        # Only asset index 2 has valid non-empty range [1..3] at offset 1
        fr = np.array([-1, 4, 1, -1, 3], dtype=np.intp)
        lr = np.array([-1, 3, 3, -1, 2], dtype=np.intp)
        off = np.array([-1, 0, 1, -1, 0], dtype=np.intp)

        got = _read_bcolz_data(
            table,
            (5, 5),
            ["open", "high", "low", "close", "volume"],
            fr,
            lr,
            off,
            read_all,
        )
        exp = _reference_read_bcolz_data(
            table,
            (5, 5),
            ["open", "high", "low", "close", "volume"],
            fr,
            lr,
            off,
            read_all,
        )
        _assert_bit_exact(got, exp)

    @pytest.mark.parametrize("read_all", [True, False])
    def test_scattered_assets_across_distant_chunks(self, read_all):
        # Create a large table (> 300k rows -> >= 3 bcolz chunks) and pick 2 assets
        # far apart so read_all=False hits the scattered single-asset slice path
        # (n_span > n_valid), plus unknown and empty slots.
        rng = np.random.default_rng(77)
        total_rows = 300_000
        base = rng.integers(1, 500_000, size=total_rows, dtype=np.uint32)
        base[rng.random(total_rows) < 0.1] = 0
        table = _make_table(
            {
                "open": base,
                "high": base + 100,
                "low": base,
                "close": base,
                "volume": rng.integers(0, 10_000, size=total_rows, dtype=np.uint32),
            }
        )

        # 2 distant assets (row 10..15 and row 299990..299995) + 1 unknown + 1 empty
        fr = np.array([10, -1, 299_990, 50], dtype=np.intp)
        lr = np.array([15, -1, 299_995, 40], dtype=np.intp)
        off = np.array([0, -1, 2, 0], dtype=np.intp)
        cols = ["open", "high", "low", "close", "volume"]

        got = _read_bcolz_data(table, (10, 4), cols, fr, lr, off, read_all)
        exp = _reference_read_bcolz_data(table, (10, 4), cols, fr, lr, off, read_all)
        _assert_bit_exact(got, exp)

    @pytest.mark.parametrize("read_all", [True, False])
    def test_coalesced_and_full_lifetimes_bit_exact(self, read_all):
        # Exercise all_full blocks, partial-lifetime blocks, > 8 and > 16 width
        # tail blocks (nassets=25), zero sentinels, unknown sids, and coalesced chunks.
        rng = np.random.default_rng(2027)
        n_days = 40
        n_known = 25
        nassets = 29

        starts_abs = {}
        ends_abs = {}
        starts_cal = {}
        open_vals = []
        close_vals = []
        vol_vals = []
        row_idx = 0

        for sid in range(n_known):
            if sid < 18:
                # Full lifetime block (triggers all_full fast path)
                sc, ec = 0, n_days - 1
            elif sid < 22:
                sc = int(rng.integers(0, 15))
                ec = int(rng.integers(25, n_days))
            else:
                sc = int(rng.integers(0, 20))
                ec = sc + int(rng.integers(1, 15))
                ec = min(ec, n_days - 1)
            length = ec - sc + 1
            starts_abs[sid] = row_idx
            ends_abs[sid] = row_idx + length - 1
            starts_cal[sid] = sc
            row_idx += length

            for vals, hi in (
                (open_vals, 200_000),
                (close_vals, 200_000),
                (vol_vals, 50_000),
            ):
                arr = rng.integers(1, hi, size=length, dtype=np.uint32)
                arr[rng.random(length) < 0.15] = 0
                vals.extend(arr.tolist())

        table = _make_table(
            {
                "open": open_vals,
                "high": [min(v + 250, 250_000) for v in open_vals],
                "low": open_vals,
                "close": close_vals,
                "volume": vol_vals,
            }
        )
        req = pd.Index(
            list(range(10)) + [999] + list(range(10, n_known)) + [998, 997, 996],
            dtype=np.int64,
        )
        assert len(req) == nassets

        for qstart, qend in [(0, n_days - 1), (5, 25), (15, 35)]:
            fr, lr, off = _compute_row_slices(
                starts_abs, ends_abs, starts_cal, qstart, qend, req
            )
            exp_fr, exp_lr, exp_off = _reference_compute_row_slices(
                starts_abs, ends_abs, starts_cal, qstart, qend, req
            )
            np.testing.assert_array_equal(fr, exp_fr)
            np.testing.assert_array_equal(lr, exp_lr)
            np.testing.assert_array_equal(off, exp_off)

            shape = (qend - qstart + 1, nassets)
            cols = ["open", "high", "low", "close", "volume"]
            got = _read_bcolz_data(table, shape, cols, fr, lr, off, read_all)
            exp = _reference_read_bcolz_data(table, shape, cols, fr, lr, off, read_all)
            _assert_bit_exact(got, exp)

    def test_non_contiguous_slice_inputs(self):
        table = _make_table(
            {
                "open": [1000, 2000, 3000, 4000, 5000, 6000],
                "volume": [10, 20, 30, 40, 50, 60],
            }
        )
        fr = np.array([0, 99, 2, 99], dtype=np.intp)[::2]
        lr = np.array([2, 99, 4, 99], dtype=np.intp)[::2]
        off = np.array([1, 99, 0, 99], dtype=np.intp)[::2]
        assert not fr.flags.c_contiguous

        for read_all in (True, False):
            got = _read_bcolz_data(
                table, (6, 2), ["open", "volume"], fr, lr, off, read_all
            )
            exp = _reference_read_bcolz_data(
                table, (6, 2), ["open", "volume"], fr, lr, off, read_all
            )
            _assert_bit_exact(got, exp)
