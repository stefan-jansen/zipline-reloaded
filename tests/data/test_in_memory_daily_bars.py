import numpy as np
import pandas as pd
import pytest

from zipline.assets import AssetFinder
from zipline.assets.asset_writer import AssetDBWriter
from zipline.data.bar_reader import NoDataForSid, NoDataOnDate
from zipline.data.data_portal import DataPortal
from zipline.data.in_memory_daily_bars import InMemoryDailyBarReader
from zipline.testing.fixtures import (
    WithTmpDir,
    WithTradingCalendars,
    ZiplineTestCase,
)


class InMemoryDailyBarReaderTestCase(
    WithTmpDir,
    WithTradingCalendars,
    ZiplineTestCase,
):
    TRADING_CALENDAR_STRS = ("XNYS",)
    TRADING_CALENDAR_PRIMARY_CAL = "XNYS"

    @classmethod
    def init_class_fixtures(cls):
        super().init_class_fixtures()
        cls.sessions = cls.trading_calendar.sessions_in_range(
            pd.Timestamp("2020-01-02"),
            pd.Timestamp("2020-01-08"),
        )

    def _make_frames_and_reader(self, tz=None, verify_indices=True):
        # sid 0: complete series with positive volume every session
        # sid 1: no trade on 2020-01-03 and 2020-01-07 (zero volume, NaN close)
        # sid 2: starts trading on 2020-01-06 (zero volume before that)
        # sid 3: positive close on every bar, zero volume on 2020-01-03 and 2020-01-07
        # sid 4: positive close on every bar, zero volume on all sessions
        index = self.sessions.tz_localize(tz) if tz is not None else self.sessions
        closes = pd.DataFrame(
            {
                0: [10.0, 11.0, 12.0, 13.0, 14.0],
                1: [20.0, np.nan, 22.0, 23.0, np.nan],
                2: [np.nan, np.nan, 30.0, 31.0, 32.0],
                3: [10.0, 10.0, 12.0, 12.0, 14.0],
                4: [10.0, 10.0, 12.0, 12.0, 14.0],
            },
            index=index,
        )
        volumes = pd.DataFrame(
            {
                0: [1000, 1000, 1000, 1000, 1000],
                1: [500, 0, 600, 700, 0],
                2: [0, 0, 800, 900, 1000],
                3: [100, 0, 200, 0, 300],
                4: [0, 0, 0, 0, 0],
            },
            index=index,
            columns=closes.columns,
        )
        frames = {
            "open": closes.copy(),
            "high": closes.copy(),
            "low": closes.copy(),
            "close": closes,
            "volume": volumes,
        }
        currency_codes = pd.Series({sid: "USD" for sid in closes.columns})
        reader = InMemoryDailyBarReader(
            frames,
            self.trading_calendar,
            currency_codes,
            verify_indices=verify_indices,
        )
        return reader

    def _make_assets(self, sids, name=None):
        if name is None:
            name = f"assets_{self._testMethodName}.sqlite"
        db_path = self.tmpdir.getpath(name)
        writer = AssetDBWriter(db_path)
        start = self.sessions[0]
        end = self.sessions[-1]
        equities = pd.DataFrame(
            {
                "symbol": [f"SYM{sid}" for sid in sids],
                "asset_name": [f"SYM{sid}" for sid in sids],
                "start_date": [start] * len(sids),
                "end_date": [end] * len(sids),
                "auto_close_date": [end + pd.Timedelta(days=1)] * len(sids),
                "exchange": ["NYSE"] * len(sids),
            },
            index=pd.Index(sids, dtype="int64"),
        )
        exchanges = pd.DataFrame(
            {"exchange": ["NYSE"], "country_code": ["US"]},
        )
        writer.write(equities=equities, exchanges=exchanges)
        finder = AssetFinder(db_path)
        return finder, {sid: finder.retrieve_asset(sid) for sid in sids}

    def test_first_trading_day_and_last_available_dt(self):
        reader = self._make_frames_and_reader()

        assert reader.first_trading_day == self.sessions[0]
        assert reader.last_available_dt == self.sessions[-1]

    def test_get_value_validates_dates_and_sids(self):
        reader = self._make_frames_and_reader()
        _, assets = self._make_assets([0, 1, 2, 3, 4])

        assert reader.get_value(1, self.sessions[0], "close") == 20.0
        assert np.isnan(reader.get_value(1, self.sessions[1], "close"))

        # Accepts tz-aware UTC session labels as well as Asset objects.
        utc_day = self.sessions[0].tz_localize("UTC")
        assert reader.get_value(assets[1], utc_day, "close") == 20.0

        holiday = pd.Timestamp("2020-01-01")
        with pytest.raises(NoDataOnDate):
            reader.get_value(1, holiday, "close")

        with pytest.raises(NoDataOnDate):
            reader.get_value(1, self.sessions[-1] + pd.Timedelta(days=1), "close")

        with pytest.raises(NoDataForSid):
            reader.get_value(999, self.sessions[0], "close")

        # Handles tz-aware session indexes with both naive and tz-aware inputs.
        utc_reader = self._make_frames_and_reader(tz="UTC", verify_indices=False)
        utc_session = utc_reader.sessions[0]
        assert utc_reader.get_value(1, self.sessions[0], "close") == 20.0
        assert utc_reader.get_value(1, utc_session, "close") == 20.0
        assert (
            utc_reader.get_value(1, utc_session.tz_convert("US/Eastern"), "close")
            == 20.0
        )

    def test_get_last_traded_dt_respects_dt_vantage_point(self):
        reader = self._make_frames_and_reader()
        _, assets = self._make_assets([0, 1, 2, 3, 4], "known.sqlite")
        _, unknown_map = self._make_assets([999], "unknown.sqlite")

        # sid 1 has close=[20.0, NaN, 22.0, 23.0, NaN] and
        # volume=[500, 0, 600, 700, 0].
        # Querying on 2020-01-03 (no trade) or weekend 2020-01-04 must not look
        # ahead to 2020-01-06 or 2020-01-07.
        assert (
            reader.get_last_traded_dt(assets[1], self.sessions[0]) == self.sessions[0]
        )
        assert (
            reader.get_last_traded_dt(assets[1], self.sessions[1]) == self.sessions[0]
        )
        assert (
            reader.get_last_traded_dt(assets[1], pd.Timestamp("2020-01-04"))
            == self.sessions[0]
        )
        utc_hole = self.sessions[1].tz_localize("UTC")
        assert reader.get_last_traded_dt(assets[1], utc_hole) == self.sessions[0]
        assert (
            reader.get_last_traded_dt(assets[1], self.sessions[2]) == self.sessions[2]
        )
        assert (
            reader.get_last_traded_dt(assets[1], self.sessions[-1]) == self.sessions[3]
        )

        # sid 2 has no trade before 2020-01-06.
        assert pd.isna(reader.get_last_traded_dt(assets[2], self.sessions[1]))
        assert (
            reader.get_last_traded_dt(assets[2], self.sessions[2]) == self.sessions[2]
        )

        # sid 3 has close=[10, 10, 12, 12, 14] and volume=[100, 0, 200, 0, 300].
        assert (
            reader.get_last_traded_dt(assets[3], self.sessions[1]) == self.sessions[0]
        )
        assert (
            reader.get_last_traded_dt(assets[3], self.sessions[3]) == self.sessions[2]
        )

        # sid 4 has zero volume on all sessions.
        assert pd.isna(reader.get_last_traded_dt(assets[4], self.sessions[-1]))

        # Dates before the first session and unknown assets return NaT.
        assert pd.isna(reader.get_last_traded_dt(assets[0], pd.Timestamp(0, tz="UTC")))
        assert pd.isna(reader.get_last_traded_dt(assets[0], pd.Timestamp("2019-12-31")))
        assert pd.isna(reader.get_last_traded_dt(unknown_map[999], self.sessions[0]))

    def test_data_portal_integration(self):
        # Three-bar case: closes=[10, 10, 12], volumes=[100, 0, 200].
        three_sessions = self.sessions[:3]
        three_closes = pd.DataFrame(
            {
                0: [10.0, 10.0, 12.0],
                1: [10.0, 10.0, 12.0],
                2: [np.nan, np.nan, 12.0],
            },
            index=three_sessions,
        )
        three_frames = {
            "open": three_closes.copy(),
            "high": three_closes.copy(),
            "low": three_closes.copy(),
            "close": three_closes,
            "volume": pd.DataFrame(
                {
                    0: [100, 0, 200],
                    1: [0, 0, 0],
                    2: [0, 0, 200],
                },
                index=three_sessions,
                columns=three_closes.columns,
            ),
        }
        reader = InMemoryDailyBarReader(
            three_frames,
            self.trading_calendar,
            pd.Series({0: "USD", 1: "USD", 2: "USD"}),
        )
        finder, assets = self._make_assets([0, 1, 2], "three_bar.sqlite")
        portal = DataPortal(
            asset_finder=finder,
            trading_calendar=self.trading_calendar,
            first_trading_day=three_sessions[0],
            equity_daily_reader=reader,
        )

        # Zero-volume bar with non-null close must not count as a trade.
        assert (
            portal.get_spot_value(assets[0], "last_traded", three_sessions[1], "daily")
            == three_sessions[0]
        )
        # All-zero volume returns NaT even when closes are populated.
        assert pd.isna(
            portal.get_spot_value(assets[1], "last_traded", three_sessions[2], "daily")
        )
        # Later positive volume past dt must not leak backward.
        assert pd.isna(
            portal.get_spot_value(assets[2], "last_traded", three_sessions[1], "daily")
        )
        assert (
            portal.get_spot_value(assets[2], "last_traded", three_sessions[2], "daily")
            == three_sessions[2]
        )

        # Full-fixture integration with forward-filled history window.
        full_reader = self._make_frames_and_reader()
        full_finder, full_assets = self._make_assets([0, 1, 2, 3, 4])
        full_portal = DataPortal(
            asset_finder=full_finder,
            trading_calendar=self.trading_calendar,
            first_trading_day=self.sessions[0],
            equity_daily_reader=full_reader,
        )

        assert (
            full_portal.get_spot_value(
                full_assets[1], "close", self.sessions[0], "daily"
            )
            == 20.0
        )
        assert (
            full_portal.get_spot_value(
                full_assets[1], "last_traded", self.sessions[1], "daily"
            )
            == self.sessions[0]
        )
        assert pd.isna(
            full_portal.get_spot_value(
                full_assets[2], "last_traded", self.sessions[1], "daily"
            )
        )
        assert (
            full_portal.get_spot_value(
                full_assets[3], "last_traded", self.sessions[1], "daily"
            )
            == self.sessions[0]
        )
        assert pd.isna(
            full_portal.get_spot_value(
                full_assets[4], "last_traded", self.sessions[-1], "daily"
            )
        )

        # Forward-filled history window respects end_dt without looking ahead.
        hist = full_portal.get_history_window(
            [full_assets[1], full_assets[2]],
            self.sessions[1],
            2,
            "1d",
            "price",
            "daily",
            ffill=True,
        )
        np.testing.assert_allclose(hist[full_assets[1]].values, [20.0, 20.0])
        assert np.isnan(hist[full_assets[2]].values).all()
