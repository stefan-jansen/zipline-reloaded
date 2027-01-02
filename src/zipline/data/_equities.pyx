#
# Copyright 2015 Quantopian, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
import bcolz
cimport cython
from cpython cimport bool
from cpython.dict cimport PyDict_GetItemWithError
from cpython.exc cimport PyErr_Occurred
from cpython.long cimport PyLong_FromSsize_t
from cpython.number cimport PyNumber_Index
from cpython.ref cimport PyObject

from numpy import (
    ascontiguousarray,
    empty,
    float64,
    int64,
    intp,
    uint32,
)
from numpy cimport (
    PyArray_Check,
    PyArray_DATA,
    float64_t,
    import_array,
    int64_t,
    intp_t,
    ndarray,
    uint32_t,
    uint8_t,
    uint64_t,
)
from libc.math cimport NAN
ctypedef object carray_t
ctypedef object ctable_t
ctypedef object Timestamp_t
ctypedef object DatetimeIndex_t
ctypedef object Int64Index_t

import_array()

_PRICE_COLUMNS = frozenset(('open', 'high', 'low', 'close'))


@cython.boundscheck(False)
@cython.wraparound(False)
cdef inline int _fill_row_slice(
    dict asset_starts_absolute,
    dict asset_ends_absolute,
    dict asset_starts_calendar,
    intp_t query_start,
    intp_t query_end,
    intp_t i,
    object key_obj,
    intp_t* first_ptr,
    intp_t* last_ptr,
    intp_t* offset_ptr,
    uint8_t* any_hits,
) except -1:
    cdef PyObject* val_ptr = PyDict_GetItemWithError(asset_starts_absolute, key_obj)
    cdef intp_t asset_start_data
    cdef intp_t asset_end_data
    cdef intp_t asset_start_calendar
    cdef intp_t asset_end_calendar
    cdef intp_t d1
    cdef intp_t d2

    if val_ptr == NULL:
        if PyErr_Occurred():
            return -1
        # Unknown asset, leave its slot empty.
        first_ptr[i] = -1
        last_ptr[i] = -1
        offset_ptr[i] = -1
        return 0

    any_hits[0] = 1
    asset_start_data = <intp_t>(<object>val_ptr)

    val_ptr = PyDict_GetItemWithError(asset_ends_absolute, key_obj)
    if val_ptr == NULL:
        if not PyErr_Occurred():
            raise KeyError(key_obj)
        return -1
    asset_end_data = <intp_t>(<object>val_ptr)

    val_ptr = PyDict_GetItemWithError(asset_starts_calendar, key_obj)
    if val_ptr == NULL:
        if not PyErr_Occurred():
            raise KeyError(key_obj)
        return -1
    asset_start_calendar = <intp_t>(<object>val_ptr)

    asset_end_calendar = (
        asset_start_calendar + (asset_end_data - asset_start_data)
    )

    d1 = query_start - asset_start_calendar
    first_ptr[i] = asset_start_data + (d1 if d1 > 0 else 0)

    d2 = asset_end_calendar - query_end
    last_ptr[i] = asset_end_data - (d2 if d2 > 0 else 0)

    d2 = asset_start_calendar - query_start
    offset_ptr[i] = d2 if d2 > 0 else 0
    return 0


@cython.boundscheck(False)
@cython.wraparound(False)
cpdef _compute_row_slices(dict asset_starts_absolute,
                          dict asset_ends_absolute,
                          dict asset_starts_calendar,
                          intp_t query_start,
                          intp_t query_end,
                          Int64Index_t requested_assets):
    """
    Core indexing functionality for loading raw data from bcolz.

    For each asset in requested assets, computes three values:

    1.) The index in the raw bcolz data of first row to load.
    2.) The index in the raw bcolz data of the last row to load.
    3.) The index in the dates of our query corresponding to the first row for
        each asset. This is non-zero iff the asset's lifetime begins partway
        through the requested query dates.

    Values for unknown sids will be populated with a value of -1.

    Parameters
    ----------
    asset_starts_absolute : dict
        Dictionary containing the index of the first row of each asset in the
        bcolz file from which we will query.
    asset_ends_absolute : dict
        Dictionary containing the index of the last row of each asset in the
        bcolz file from which we will query.
    asset_starts_calendar : dict
        Dictionary containing the index of in our calendar corresponding to the
        start date of each asset
    query_start : intp
        Start index in our calendar of the dates for which we're querying.
    query_end : intp
        End index in our calendar of the dates for which we're querying.
    requested_assets : pandas.Int64Index
        The assets for which we want to load data.

    Returns
    -------
    first_rows, last_rows, offsets : 3-tuple of ndarrays
    """
    cdef:
        intp_t nassets = len(requested_assets)

        ndarray[dtype=intp_t, ndim=1] first_row_a = empty(nassets, dtype=intp)
        ndarray[dtype=intp_t, ndim=1] last_row_a = empty(nassets, dtype=intp)
        ndarray[dtype=intp_t, ndim=1] offset_a = empty(nassets, dtype=intp)

        intp_t* first_ptr = <intp_t*>PyArray_DATA(first_row_a)
        intp_t* last_ptr = <intp_t*>PyArray_DATA(last_row_a)
        intp_t* offset_ptr = <intp_t*>PyArray_DATA(offset_a)

        object raw_values = None
        ndarray arr
        const int64_t* sids_ptr = NULL
        intp_t i
        int64_t asset
        object asset_obj
        object key_obj

        # Flag to check whether we should raise an error because we don't know
        # about any of the requested sids.
        uint8_t any_hits = 0

    # Fast path: read raw int64 sids directly without Python iteration/boxing.
    if PyArray_Check(requested_assets):
        arr = <ndarray>requested_assets
        if arr.dtype == int64 and arr.flags.c_contiguous:
            sids_ptr = <const int64_t*>PyArray_DATA(arr)
    else:
        try:
            raw_values = requested_assets._values
        except AttributeError:
            raw_values = None
        if raw_values is not None and PyArray_Check(raw_values):
            arr = <ndarray>raw_values
            if arr.dtype == int64 and arr.flags.c_contiguous:
                sids_ptr = <const int64_t*>PyArray_DATA(arr)

    if sids_ptr != NULL:
        for i in range(nassets):
            asset = sids_ptr[i]
            key_obj = PyLong_FromSsize_t(asset)
            if (
                _fill_row_slice(
                    asset_starts_absolute,
                    asset_ends_absolute,
                    asset_starts_calendar,
                    query_start,
                    query_end,
                    i,
                    key_obj,
                    first_ptr,
                    last_ptr,
                    offset_ptr,
                    &any_hits,
                )
                < 0
            ):
                raise
    else:
        for i, asset_obj in enumerate(requested_assets):
            key_obj = PyNumber_Index(asset_obj)
            if (
                _fill_row_slice(
                    asset_starts_absolute,
                    asset_ends_absolute,
                    asset_starts_calendar,
                    query_start,
                    query_end,
                    i,
                    key_obj,
                    first_ptr,
                    last_ptr,
                    offset_ptr,
                    &any_hits,
                )
                < 0
            ):
                raise

    if not any_hits:
        raise ValueError('At least one valid asset id is required.')

    return first_row_a, last_row_a, offset_a


@cython.boundscheck(False)
@cython.wraparound(False)
cdef inline void _scatter_single_price_float64(
    float64_t* out_ptr,
    const uint32_t* raw_ptr,
    intp_t count,
    intp_t nassets,
    intp_t asset_col,
    intp_t off,
    intp_t ndays,
) noexcept nogil:
    cdef:
        intp_t d
        intp_t start_d = 0
        intp_t end_d
        uint32_t v

    if off < 0:
        start_d = -off
        off = 0
    end_d = off + (count - start_d)
    if end_d > ndays:
        end_d = ndays
    for d in range(off, end_d):
        v = raw_ptr[start_d + (d - off)]
        out_ptr[d * nassets + asset_col] = ((<float64_t>v) * 0.001) if v != 0 else NAN


@cython.boundscheck(False)
@cython.wraparound(False)
cdef inline void _scatter_single_uint32(
    uint32_t* out_ptr,
    const uint32_t* raw_ptr,
    intp_t count,
    intp_t nassets,
    intp_t asset_col,
    intp_t off,
    intp_t ndays,
) noexcept nogil:
    cdef:
        intp_t d
        intp_t start_d = 0
        intp_t end_d

    if off < 0:
        start_d = -off
        off = 0
    end_d = off + (count - start_d)
    if end_d > ndays:
        end_d = ndays
    for d in range(off, end_d):
        out_ptr[d * nassets + asset_col] = raw_ptr[start_d + (d - off)]


@cython.boundscheck(False)
@cython.wraparound(False)
cdef void _scatter_price_float64(
    float64_t* out_ptr,
    const uint32_t* raw_ptr,
    intp_t raw_base,
    intp_t ndays,
    intp_t nassets,
    const intp_t* first_ptr,
    const intp_t* last_ptr,
    const intp_t* off_ptr,
) noexcept nogil:
    cdef:
        intp_t a = 0
        intp_t block_end
        intp_t b
        intp_t k
        intp_t d
        intp_t fr
        intp_t lr
        intp_t off
        intp_t end_d
        intp_t min_off
        intp_t max_end
        uint8_t all_full
        uint32_t v
        float64_t* dst
        uint64_t off_b[8]
        uint64_t len_b[8]
        intp_t row_off_b[8]

    while a < nassets:
        block_end = a + 8
        if block_end > nassets:
            block_end = nassets
        b = block_end - a

        all_full = 1
        min_off = ndays
        max_end = 0

        for k in range(b):
            fr = first_ptr[a + k]
            lr = last_ptr[a + k]
            if fr != -1 and fr <= lr:
                off = off_ptr[a + k]
                if off < 0:
                    off = 0
                end_d = off + (lr - fr + 1)
                if end_d > ndays:
                    end_d = ndays
                if end_d > off:
                    off_b[k] = <uint64_t>off
                    len_b[k] = <uint64_t>(end_d - off)
                    row_off_b[k] = (fr - raw_base) - off
                    if off < min_off:
                        min_off = off
                    if end_d > max_end:
                        max_end = end_d
                    if off != 0 or end_d != ndays:
                        all_full = 0
                    continue
            all_full = 0
            off_b[k] = <uint64_t>ndays
            len_b[k] = 0
            row_off_b[k] = 0

        if all_full:
            for d in range(ndays):
                dst = out_ptr + d * nassets + a
                for k in range(b):
                    v = raw_ptr[row_off_b[k] + d]
                    dst[k] = ((<float64_t>v) * 0.001) if v != 0 else NAN
        elif max_end == 0:
            for d in range(ndays):
                dst = out_ptr + d * nassets + a
                for k in range(b):
                    dst[k] = NAN
        else:
            for d in range(min_off):
                dst = out_ptr + d * nassets + a
                for k in range(b):
                    dst[k] = NAN

            for d in range(min_off, max_end):
                dst = out_ptr + d * nassets + a
                for k in range(b):
                    if (<uint64_t>d - off_b[k]) < len_b[k]:
                        v = raw_ptr[row_off_b[k] + d]
                        dst[k] = ((<float64_t>v) * 0.001) if v != 0 else NAN
                    else:
                        dst[k] = NAN

            for d in range(max_end, ndays):
                dst = out_ptr + d * nassets + a
                for k in range(b):
                    dst[k] = NAN

        a = block_end


@cython.boundscheck(False)
@cython.wraparound(False)
cdef void _scatter_uint32(
    uint32_t* out_ptr,
    const uint32_t* raw_ptr,
    intp_t raw_base,
    intp_t ndays,
    intp_t nassets,
    const intp_t* first_ptr,
    const intp_t* last_ptr,
    const intp_t* off_ptr,
) noexcept nogil:
    cdef:
        intp_t a = 0
        intp_t block_end
        intp_t b
        intp_t k
        intp_t d
        intp_t fr
        intp_t lr
        intp_t off
        intp_t end_d
        intp_t min_off
        intp_t max_end
        uint8_t all_full
        uint32_t* dst
        uint64_t off_b[16]
        uint64_t len_b[16]
        intp_t row_off_b[16]

    while a < nassets:
        block_end = a + 16
        if block_end > nassets:
            block_end = nassets
        b = block_end - a

        all_full = 1
        min_off = ndays
        max_end = 0

        for k in range(b):
            fr = first_ptr[a + k]
            lr = last_ptr[a + k]
            if fr != -1 and fr <= lr:
                off = off_ptr[a + k]
                if off < 0:
                    off = 0
                end_d = off + (lr - fr + 1)
                if end_d > ndays:
                    end_d = ndays
                if end_d > off:
                    off_b[k] = <uint64_t>off
                    len_b[k] = <uint64_t>(end_d - off)
                    row_off_b[k] = (fr - raw_base) - off
                    if off < min_off:
                        min_off = off
                    if end_d > max_end:
                        max_end = end_d
                    if off != 0 or end_d != ndays:
                        all_full = 0
                    continue
            all_full = 0
            off_b[k] = <uint64_t>ndays
            len_b[k] = 0
            row_off_b[k] = 0

        if all_full:
            for d in range(ndays):
                dst = out_ptr + d * nassets + a
                for k in range(b):
                    dst[k] = raw_ptr[row_off_b[k] + d]
        elif max_end == 0:
            for d in range(ndays):
                dst = out_ptr + d * nassets + a
                for k in range(b):
                    dst[k] = 0
        else:
            for d in range(min_off):
                dst = out_ptr + d * nassets + a
                for k in range(b):
                    dst[k] = 0

            for d in range(min_off, max_end):
                dst = out_ptr + d * nassets + a
                for k in range(b):
                    if (<uint64_t>d - off_b[k]) < len_b[k]:
                        dst[k] = raw_ptr[row_off_b[k] + d]
                    else:
                        dst[k] = 0

            for d in range(max_end, ndays):
                dst = out_ptr + d * nassets + a
                for k in range(b):
                    dst[k] = 0

        a = block_end


@cython.boundscheck(False)
@cython.wraparound(False)
cpdef _read_bcolz_data(ctable_t table,
                       tuple shape,
                       list columns,
                       intp_t[:] first_rows,
                       intp_t[:] last_rows,
                       intp_t[:] offsets,
                       bool read_all):
    """Load raw bcolz data for the given columns and indices.

    Parameters
    ----------
    table : bcolz.ctable
        The table from which to read.
    shape : tuple (length 2)
        The shape of the expected output arrays.
    columns : list[str]
        List of column names to read.

    first_rows : ndarray[intp]
    last_rows : ndarray[intp]
    offsets : ndarray[intp]
        Arrays in the format returned by _compute_row_slices.
    read_all : bool
        Whether to read_all sid data at once, or to read a slice from the
        carray for each sid.

    Returns
    -------
    results : list of ndarray
        A 2D array of shape `shape` for each column in `columns`.
    """
    cdef:
        intp_t ndays = shape[0]
        intp_t nassets = shape[1]
        intp_t n_first = len(first_rows)
        str column_name
        carray_t carray
        ndarray first_arr
        ndarray last_arr
        ndarray off_arr
        ndarray raw_data = None
        ndarray outbuf
        const intp_t* first_ptr
        const intp_t* last_ptr
        const intp_t* off_ptr
        intp_t asset
        intp_t single_asset = -1
        intp_t first_row
        intp_t last_row
        intp_t min_row = -1
        intp_t max_row = -1
        intp_t n_valid = 0
        intp_t chunklen
        intp_t total_len
        intp_t start_chunk
        intp_t end_chunk
        intp_t n_span
        intp_t slice_start = 0
        intp_t slice_end = 0
        intp_t raw_base = 0
        uint8_t is_price
        uint8_t coalesce_chunks
        uint8_t single_slice
        list results = []

    if not nassets == n_first == len(last_rows) == len(offsets):
        raise ValueError("Incompatible index arrays.")

    if ndays == 0 or nassets == 0:
        for column_name in columns:
            if column_name in _PRICE_COLUMNS:
                results.append(empty((ndays, nassets), dtype=float64))
            else:
                results.append(empty((ndays, nassets), dtype=uint32))
        return results

    first_arr = ascontiguousarray(first_rows, dtype=intp)
    last_arr = ascontiguousarray(last_rows, dtype=intp)
    off_arr = ascontiguousarray(offsets, dtype=intp)
    first_ptr = <const intp_t*>PyArray_DATA(first_arr)
    last_ptr = <const intp_t*>PyArray_DATA(last_arr)
    off_ptr = <const intp_t*>PyArray_DATA(off_arr)

    # Inspect index ranges once across all requested columns.
    for asset in range(nassets):
        first_row = first_ptr[asset]
        if first_row != -1:
            last_row = last_ptr[asset]
            if first_row <= last_row:
                if n_valid == 0:
                    min_row = first_row
                    max_row = last_row
                    single_asset = asset
                else:
                    if first_row < min_row:
                        min_row = first_row
                    if last_row > max_row:
                        max_row = last_row
                n_valid += 1

    for column_name in columns:
        is_price = 1 if column_name in _PRICE_COLUMNS else 0
        outbuf = empty((ndays, nassets), dtype=float64 if is_price else uint32)
        raw_data = None

        if n_valid > 0:
            carray = table[column_name]
            raw_base = 0
            single_slice = 0
            coalesce_chunks = 0

            if read_all:
                raw_data = carray[:]
            else:
                chunklen = getattr(carray, 'chunklen', 0)
                total_len = len(carray)
                if chunklen > 0 and n_valid > 1:
                    start_chunk = min_row // chunklen
                    end_chunk = max_row // chunklen
                    n_span = end_chunk - start_chunk + 1
                    if n_span < n_valid:
                        coalesce_chunks = 1
                        slice_start = start_chunk * chunklen
                        slice_end = (end_chunk + 1) * chunklen
                        if slice_end > total_len:
                            slice_end = total_len

                if coalesce_chunks:
                    raw_data = carray[slice_start:slice_end]
                    raw_base = slice_start
                elif n_valid == 1:
                    # Single valid asset: read its exact slice and scatter only it.
                    if is_price:
                        outbuf.fill(NAN)
                    else:
                        outbuf.fill(0)
                    raw_data = carray[min_row:max_row + 1]
                    if not PyArray_Check(raw_data) or (<ndarray>raw_data).dtype != uint32 or not (<ndarray>raw_data).flags.c_contiguous:
                        raw_data = ascontiguousarray(raw_data, dtype=uint32)
                    with nogil:
                        if is_price:
                            _scatter_single_price_float64(
                                <float64_t*>PyArray_DATA(outbuf),
                                <const uint32_t*>PyArray_DATA(raw_data),
                                max_row - min_row + 1,
                                nassets,
                                single_asset,
                                off_ptr[single_asset],
                                ndays,
                            )
                        else:
                            _scatter_single_uint32(
                                <uint32_t*>PyArray_DATA(outbuf),
                                <const uint32_t*>PyArray_DATA(raw_data),
                                max_row - min_row + 1,
                                nassets,
                                single_asset,
                                off_ptr[single_asset],
                                ndays,
                            )
                    raw_data = None
                    single_slice = 1
                else:
                    # Scattered slices across more chunks than valid assets.
                    if is_price:
                        outbuf.fill(NAN)
                    else:
                        outbuf.fill(0)
                    for asset in range(nassets):
                        first_row = first_ptr[asset]
                        if first_row == -1:
                            continue
                        last_row = last_ptr[asset]
                        if first_row <= last_row:
                            raw_data = carray[first_row:last_row + 1]
                            if not PyArray_Check(raw_data) or (<ndarray>raw_data).dtype != uint32 or not (<ndarray>raw_data).flags.c_contiguous:
                                raw_data = ascontiguousarray(raw_data, dtype=uint32)
                            with nogil:
                                if is_price:
                                    _scatter_single_price_float64(
                                        <float64_t*>PyArray_DATA(outbuf),
                                        <const uint32_t*>PyArray_DATA(raw_data),
                                        last_row - first_row + 1,
                                        nassets,
                                        asset,
                                        off_ptr[asset],
                                        ndays,
                                    )
                                else:
                                    _scatter_single_uint32(
                                        <uint32_t*>PyArray_DATA(outbuf),
                                        <const uint32_t*>PyArray_DATA(raw_data),
                                        last_row - first_row + 1,
                                        nassets,
                                        asset,
                                        off_ptr[asset],
                                        ndays,
                                    )
                    raw_data = None
                    single_slice = 1

            if not single_slice and raw_data is not None:
                if not PyArray_Check(raw_data) or (<ndarray>raw_data).dtype != uint32 or not (<ndarray>raw_data).flags.c_contiguous:
                    raw_data = ascontiguousarray(raw_data, dtype=uint32)
                if is_price:
                    _scatter_price_float64(
                        <float64_t*>PyArray_DATA(outbuf),
                        <const uint32_t*>PyArray_DATA(raw_data),
                        raw_base,
                        ndays,
                        nassets,
                        first_ptr,
                        last_ptr,
                        off_ptr,
                    )
                else:
                    _scatter_uint32(
                        <uint32_t*>PyArray_DATA(outbuf),
                        <const uint32_t*>PyArray_DATA(raw_data),
                        raw_base,
                        ndays,
                        nassets,
                        first_ptr,
                        last_ptr,
                        off_ptr,
                    )
                raw_data = None
        else:
            if is_price:
                outbuf.fill(NAN)
            else:
                outbuf.fill(0)

        results.append(outbuf)
    return results
