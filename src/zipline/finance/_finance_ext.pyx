cimport cython
from cpython cimport PyObject
from libc.math cimport NAN, sqrt
from numpy cimport PyArray_DATA, PyArray_DIM

cimport numpy as np
import numpy as np
import pandas as pd

from zipline._protocol cimport InnerPosition
from zipline.assets._assets cimport Future


cpdef update_position_last_sale_prices(positions, get_price, dt):
    """Update the positions' last sale prices.

    Parameters
    ----------
    positions : OrderedDict
        The positions to update.
    get_price : callable[Asset, float]
        The function to retrieve the price for the asset.
    dt : pd.Timestamp
        The dt to set as the last sale date if the price is not nan.
    """
    cdef InnerPosition inner_position
    cdef np.float64_t last_sale_price

    for outer_position in positions.values():
        inner_position = outer_position.inner_position

        last_sale_price = get_price(inner_position.asset)

        # inline ~isnan because this gets called once per position per minute
        if last_sale_price == last_sale_price:
            inner_position.last_sale_price = last_sale_price
            inner_position.last_sale_date = dt


@cython.final
cdef class PositionStats:
    """Computed values from the current positions.

    Attributes
    ----------
    gross_exposure : float64
        The gross position exposure.
    gross_value : float64
        The gross position value.
    long_exposure : float64
        The exposure of just the long positions.
    long_value : float64
        The value of just the long positions.
    net_exposure : float64
        The net position exposure.
    net_value : float64
        The net position value.
    short_exposure : float64
        The exposure of just the short positions.
    short_value : float64
        The value of just the short positions.
    longs_count : int64
        The number of long positions.
    shorts_count : int64
        The number of short positions.
    position_exposure_array : np.ndarray[float64]
        The exposure of each position in the same order as
        ``position_tracker.positions``.
    position_exposure_series : pd.Series[float64]
        The exposure of each position in the same order as
        ``position_tracker.positions``. The index is the numeric sid of each
        asset.

    Notes
    -----
    ``position_exposure_array`` and ``position_exposure_series`` share the same
    underlying memory. The array interface should be preferred if you are doing
    access each minute for better performance.

    ``position_exposure_array`` and ``position_exposure_series`` may be mutated
    when the position tracker next updates the stats. Do not rely on these
    objects being preserved across accesses to ``stats``. If you need to freeze
    the values, you must take a copy.
    """
    cdef readonly np.float64_t gross_exposure
    cdef readonly np.float64_t gross_value
    cdef readonly np.float64_t long_exposure
    cdef readonly np.float64_t long_value
    cdef readonly np.float64_t net_exposure
    cdef readonly np.float64_t net_value
    cdef readonly np.float64_t short_exposure
    cdef readonly np.float64_t short_value
    cdef readonly np.uint64_t longs_count
    cdef readonly np.uint64_t shorts_count
    cdef readonly object position_exposure_array

    # These are the same memory exposed through ``position_exposure_array``
    # and ``position_exposure_series``. These are hidden from Python.
    cdef object underlying_value_array
    cdef object underlying_index_array
    cdef object _position_exposure_series

    @classmethod
    def new(cls):
        cdef PositionStats self = cls()
        self.underlying_value_array = self.position_exposure_array = np.array(
            [], dtype='float64',
        )
        self.underlying_index_array = np.array([], dtype='int64')
        self._position_exposure_series = None
        return self

    @property
    def position_exposure_series(self):
        cdef Py_ssize_t n = len(self.position_exposure_array)
        if (
            self._position_exposure_series is None
            or len(self._position_exposure_series) != n
        ):
            self._position_exposure_series = pd.Series(
                self.position_exposure_array,
                index=self.underlying_index_array[:n],
                copy=False,
            )
        return self._position_exposure_series


cpdef calculate_position_tracker_stats(positions, PositionStats stats):
    """Calculate various stats about the current positions.

    Parameters
    ----------
    positions : OrderedDict
        The ordered dictionary of positions.

    Returns
    -------
    position_stats : PositionStats
        The computed statistics.
    """
    cdef Py_ssize_t npos = len(positions)
    cdef np.ndarray index
    cdef np.ndarray position_exposure

    cdef np.ndarray old_index = stats.underlying_index_array
    cdef np.ndarray old_position_exposure = stats.underlying_value_array

    cdef np.float64_t value
    cdef np.float64_t exposure

    cdef np.float64_t net_value
    cdef np.float64_t gross_value
    cdef np.float64_t long_value = 0.0
    cdef np.float64_t short_value = 0.0

    cdef np.float64_t net_exposure
    cdef np.float64_t gross_exposure
    cdef np.float64_t long_exposure = 0.0
    cdef np.float64_t short_exposure = 0.0

    cdef np.uint64_t longs_count = 0
    cdef np.uint64_t shorts_count = 0

    # Invalidate any lazily materialized Series so subsequent accesses observe
    # the updated arrays and a fresh pandas Index.
    if stats._position_exposure_series is not None:
        stats._position_exposure_series = None

    cdef Py_ssize_t old_len = 0 if old_index is None else <Py_ssize_t>PyArray_DIM(old_index, 0)

    # attempt to reuse the memory of the old exposure arrays
    if old_len < npos:
        # we don't have enough space in the cached buffer, allocate a new
        # array
        stats.underlying_index_array = index = np.empty(npos, dtype='int64')
        stats.underlying_value_array = position_exposure = np.empty(
            npos,
            dtype='float64',
        )

        stats.position_exposure_array = position_exposure
    elif old_len > npos:
        # we have more space than needed, slice off the extra but leave it
        # available
        index = old_index[:npos]
        position_exposure = old_position_exposure[:npos]

        stats.position_exposure_array = position_exposure
    else:
        # we have exactly the right amount of space, no slicing or allocation
        # needed
        index = old_index
        position_exposure = old_position_exposure

        if stats.position_exposure_array is not position_exposure:
            stats.position_exposure_array = position_exposure

    cdef InnerPosition position
    cdef Py_ssize_t ix = 0
    cdef np.int64_t* index_ptr = NULL
    cdef np.float64_t* exposure_ptr = NULL

    if npos > 0:
        index_ptr = <np.int64_t*>PyArray_DATA(index)
        exposure_ptr = <np.float64_t*>PyArray_DATA(position_exposure)

        with cython.boundscheck(False), cython.wraparound(False):
            for outer_position in positions.values():
                position = outer_position.inner_position

                # NOTE: this loop does a lot of stuff!
                # we call this function every time the portfolio value is needed,
                # which is at least once per simulation day, so let's not iterate
                # through every single position multiple times.
                exposure = position.amount * position.last_sale_price

                if type(position.asset) is Future:
                    # Futures don't have an inherent position value.
                    value = 0.0

                    # unchecked cast, this is safe because we do a type check above
                    exposure *= (<Future>position.asset).price_multiplier
                else:
                    value = exposure

                if exposure > 0:
                    longs_count += 1
                    long_value += value
                    long_exposure += exposure
                elif exposure < 0:
                    shorts_count += 1
                    short_value += value
                    short_exposure += exposure

                index_ptr[ix] = position.asset.sid
                exposure_ptr[ix] = exposure

                ix += 1

    net_value = long_value + short_value
    gross_value = long_value - short_value

    net_exposure = long_exposure + short_exposure
    gross_exposure = long_exposure - short_exposure

    stats.gross_exposure = gross_exposure
    stats.gross_value = gross_value
    stats.long_exposure = long_exposure
    stats.long_value = long_value
    stats.longs_count = longs_count
    stats.net_exposure = net_exposure
    stats.net_value = net_value
    stats.short_exposure = short_exposure
    stats.short_value = short_value
    stats.shorts_count = shorts_count


@cython.boundscheck(False)
@cython.wraparound(False)
@cython.cdivision(True)
cpdef minute_annual_volatility(np.ndarray[np.int64_t] date_labels,
                               np.ndarray[np.float64_t] minute_returns,
                               np.ndarray[np.float64_t] daily_returns):
    """Pre-compute the minute cumulative volatility field.
    """
    cdef Py_ssize_t n_minutes = minute_returns.shape[0]
    cdef np.ndarray[np.float64_t, ndim=1] out = np.empty(
        n_minutes, dtype=np.float64,
    )
    if n_minutes == 0:
        return out

    if date_labels.shape[0] != n_minutes:
        raise ValueError(
            "date_labels and minute_returns must have the same length."
        )

    if not date_labels.flags.c_contiguous:
        date_labels = np.ascontiguousarray(date_labels, dtype=np.int64)
    if not minute_returns.flags.c_contiguous:
        minute_returns = np.ascontiguousarray(minute_returns, dtype=np.float64)
    if not daily_returns.flags.c_contiguous:
        daily_returns = np.ascontiguousarray(daily_returns, dtype=np.float64)

    cdef Py_ssize_t n_daily = daily_returns.shape[0]
    cdef const np.int64_t* dates_ptr = <const np.int64_t*>PyArray_DATA(date_labels)
    cdef const np.float64_t* min_ret_ptr = <const np.float64_t*>PyArray_DATA(minute_returns)
    cdef const np.float64_t* day_ret_ptr = <const np.float64_t*>PyArray_DATA(daily_returns)
    cdef np.float64_t* out_ptr = <np.float64_t*>PyArray_DATA(out)

    cdef np.int64_t previous_date = dates_ptr[0]
    cdef np.int64_t current_date
    cdef np.int64_t day_ix = 0
    cdef np.float64_t annualization_factor = sqrt(252.0)
    cdef np.float64_t base_ret = 0.0
    cdef np.float64_t s1 = 0.0
    cdef np.float64_t m2 = 0.0
    cdef np.float64_t mean_old = 0.0
    cdef np.float64_t m2_over_m = 0.0
    cdef np.float64_t inv_m1 = 0.5
    cdef np.float64_t todays_prod = 1.0
    cdef np.float64_t u
    cdef np.float64_t u_curr
    cdef np.float64_t delta
    cdef np.float64_t delta_old
    cdef np.float64_t delta_new
    cdef np.float64_t variance
    cdef Py_ssize_t ix = 0

    # First day (day_ix == 0): outputs are NaN until the first date transition.
    while ix < n_minutes and dates_ptr[ix] == previous_date:
        out_ptr[ix] = NAN
        ix += 1

    with nogil:
        while ix < n_minutes:
            if day_ix >= n_daily:
                with gil:
                    raise IndexError(
                        f"index {day_ix} is out of bounds for axis 0 with size {n_daily}"
                    )

            current_date = dates_ptr[ix]
            if day_ix == 0:
                base_ret = day_ret_ptr[0]
                s1 = 0.0
                m2 = 0.0
            else:
                u = day_ret_ptr[day_ix] - base_ret
                delta_old = u - s1 / day_ix
                s1 += u
                delta_new = u - s1 / (day_ix + 1)
                m2 += delta_old * delta_new

            previous_date = current_date
            day_ix += 1
            mean_old = s1 / day_ix
            m2_over_m = m2 / day_ix
            inv_m1 = 1.0 / (<np.float64_t>(day_ix + 1))
            todays_prod = 1.0

            while ix < n_minutes and dates_ptr[ix] == current_date:
                todays_prod *= 1.0 + min_ret_ptr[ix]
                u_curr = (todays_prod - 1.0) - base_ret
                delta = u_curr - mean_old
                variance = m2_over_m + delta * delta * inv_m1
                if variance < 0.0:
                    variance = 0.0
                out_ptr[ix] = sqrt(variance) * annualization_factor
                ix += 1

    return out
