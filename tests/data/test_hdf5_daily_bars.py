import numpy as np
import pandas as pd

from zipline.assets import Equity, ExchangeInfo
from zipline.data.hdf5_daily_bars import (
    FIELDS,
    HDF5DailyBarReader,
    HDF5DailyBarWriter,
    MultiCountryDailyBarReader,
)
import zipline.testing.fixtures as zp_fixtures
from zipline.testing.predicates import assert_equal


class H5WriterTestCase(zp_fixtures.WithTmpDir, zp_fixtures.ZiplineTestCase):
    def test_write_empty_country(self):
        """Test that we can write an empty country to an HDF5 daily bar writer.

        This is useful functionality for some tests, but it requires a bunch of
        special cased logic in the writer.
        """
        path = self.tmpdir.getpath("empty.h5")
        writer = HDF5DailyBarWriter(path, date_chunk_size=30)
        writer.write_from_sid_df_pairs("US", iter(()))

        reader = HDF5DailyBarReader.from_path(path, "US")

        assert_equal(reader.sids, np.array([], dtype="int64"))

        empty_dates = np.array([], dtype="datetime64[ns]")
        assert_equal(reader.asset_start_dates, empty_dates)
        assert_equal(reader.asset_end_dates, empty_dates)
        assert_equal(reader.dates, empty_dates)

    def test_write_empty_country_with_scaling_factors(self):
        path = self.tmpdir.getpath("empty_custom_scaling.h5")
        writer = HDF5DailyBarWriter(path, date_chunk_size=30)
        scaling_factors = {
            "open": 100,
            "high": 100,
            "low": 100,
            "close": 100,
            "volume": 10,
        }
        writer.write_from_sid_df_pairs(
            "US",
            iter(()),
            scaling_factors=scaling_factors,
        )

        reader = HDF5DailyBarReader.from_path(path, "US")
        assert_equal(reader.sids, np.array([], dtype="int64"))
        for field in FIELDS:
            assert reader._read_scaling_factor(field) == scaling_factors[field]

    def test_currency_codes_missing_sids_and_empty_country(self):
        path = self.tmpdir.getpath("currency_lookup.h5")
        writer = HDF5DailyBarWriter(path, date_chunk_size=30)
        dates = pd.to_datetime(["2014-01-02", "2014-01-03"])
        frame_1 = pd.DataFrame(
            {
                "open": [10.0, 11.0],
                "high": [12.0, 13.0],
                "low": [9.0, 10.0],
                "close": [11.0, 12.0],
                "volume": [100, 200],
            },
            index=dates,
        )
        frame_3 = pd.DataFrame(
            {
                "open": [20.0, 21.0],
                "high": [22.0, 23.0],
                "low": [19.0, 20.0],
                "close": [21.0, 22.0],
                "volume": [300, 400],
            },
            index=dates,
        )
        writer.write_from_sid_df_pairs(
            "US",
            [(1, frame_1), (3, frame_3)],
            currency_codes=pd.Series({1: "USD", 3: "USD"}),
        )
        writer.write_from_sid_df_pairs("CA", iter(()))

        us_reader = HDF5DailyBarReader.from_path(path, "US")
        assert_equal(
            us_reader.currency_codes(np.array([-1, 1, 2, 3, 4, 99])),
            np.array([None, "USD", None, "USD", None, None], dtype=object),
        )
        assert_equal(
            us_reader.currency_codes(np.array([4, 99])),
            np.array([None, None], dtype=object),
        )
        assert_equal(
            us_reader.currency_codes(np.array([], dtype="int64")),
            np.array([], dtype=object),
        )

        ca_reader = HDF5DailyBarReader.from_path(path, "CA")
        assert_equal(
            ca_reader.currency_codes(np.array([1, 2])),
            np.array([None, None], dtype=object),
        )
        assert_equal(
            ca_reader.currency_codes(np.array([], dtype="int64")),
            np.array([], dtype=object),
        )

    def test_get_last_traded_dt_unknown_sids(self):
        path = self.tmpdir.getpath("last_traded_unknown.h5")
        writer = HDF5DailyBarWriter(path, date_chunk_size=30)
        dates = pd.to_datetime(["2014-01-02", "2014-01-03"])
        frame_1 = pd.DataFrame(
            {
                "open": [10.0, 11.0],
                "high": [12.0, 13.0],
                "low": [9.0, 10.0],
                "close": [11.0, 12.0],
                "volume": [100, 0],
            },
            index=dates,
        )
        frame_3 = pd.DataFrame(
            {
                "open": [20.0, 21.0],
                "high": [22.0, 23.0],
                "low": [19.0, 20.0],
                "close": [21.0, 22.0],
                "volume": [0, 400],
            },
            index=dates,
        )
        writer.write_from_sid_df_pairs(
            "US",
            [(1, frame_1), (3, frame_3)],
            currency_codes=pd.Series({1: "USD", 3: "USD"}),
        )
        writer.write_from_sid_df_pairs("CA", iter(()))

        us_reader = HDF5DailyBarReader.from_path(path, "US")
        ca_reader = HDF5DailyBarReader.from_path(path, "CA")
        exchange = ExchangeInfo("TEST", "TEST", "US")

        assert_equal(
            us_reader.get_last_traded_dt(Equity(1, exchange, symbol="A"), dates[-1]),
            dates[0],
        )
        assert_equal(
            us_reader.get_last_traded_dt(Equity(3, exchange, symbol="C"), dates[-1]),
            dates[1],
        )

        # Missing sids below min, between stored sids, and above max must all
        # return NaT instead of raising IndexError or returning another sid's date.
        for missing_sid in (0, 2, 4, 99):
            assert_equal(
                us_reader.get_last_traded_dt(
                    Equity(missing_sid, exchange, symbol=f"M{missing_sid}"),
                    dates[-1],
                ),
                pd.NaT,
            )

        assert_equal(
            ca_reader.get_last_traded_dt(Equity(1, exchange, symbol="CA1"), dates[-1]),
            pd.NaT,
        )

    def test_multi_country_attributes(self):
        path = self.tmpdir.getpath("multi.h5")
        writer = HDF5DailyBarWriter(path, date_chunk_size=30)

        US = pd.DataFrame(
            data=np.ones((3, 5)),
            index=pd.to_datetime(["2014-01-02", "2014-01-03", "2014-01-06"]),
            columns=np.arange(1, 6),
        )

        CA = pd.DataFrame(
            data=np.ones((2, 4)) * 2,
            index=pd.to_datetime(["2014-01-04", "2014-01-07"]),
            columns=np.arange(100, 104),
        )

        def ohlcv(frame):
            return {
                "open": frame,
                "high": frame,
                "low": frame,
                "close": frame,
                "volume": frame,
            }

        writer.write("US", ohlcv(US))
        writer.write("CA", ohlcv(CA))

        reader = MultiCountryDailyBarReader.from_path(path)
        assert_equal(reader.countries, {"US", "CA"})
        assert_equal(
            reader.sessions,
            pd.to_datetime(
                [
                    "2014-01-02",
                    "2014-01-03",
                    "2014-01-04",
                    "2014-01-06",
                    "2014-01-07",
                ]
            ),
        )
