import numpy as np
import pandas as pd

from zipline.assets import AssetDBWriter, AssetFinder, Equity, ExchangeInfo
from zipline.data.adjustments import SQLiteAdjustmentReader, SQLiteAdjustmentWriter
from zipline.data.bcolz_minute_bars import BcolzMinuteBarReader, BcolzMinuteBarWriter
from zipline.data.data_portal import DataPortal
from zipline.data.resample import MinuteResampleSessionBarReader
from zipline.testing.fixtures import WithTmpDir, ZiplineTestCase
from zipline.utils.calendar_utils import get_calendar


class _StubMinuteBarReader:
    """Minimal minute bar reader returning configurable get_last_traded_dt values."""

    def __init__(self, calendar, first_trading_day, last_available_dt, last_traded_map):
        self._calendar = calendar
        self._first_trading_day = first_trading_day
        self._last_available_dt = last_available_dt
        self._last_traded_map = last_traded_map

    @property
    def trading_calendar(self):
        return self._calendar

    @property
    def first_trading_day(self):
        return self._first_trading_day

    @property
    def last_available_dt(self):
        return self._last_available_dt

    def get_last_traded_dt(self, asset, dt):
        return self._last_traded_map.get((asset.sid, dt), pd.NaT)


class TestMinuteResampleSessionBarReaderLastTraded(WithTmpDir, ZiplineTestCase):
    START_DATE = pd.Timestamp("2020-01-02")
    END_DATE = pd.Timestamp("2020-01-07")

    @classmethod
    def init_class_fixtures(cls):
        super().init_class_fixtures()
        cls.calendar = get_calendar("XNYS")
        cls.sessions = cls.calendar.sessions_in_range(cls.START_DATE, cls.END_DATE)

        bcolz_dir = cls.tmpdir.makedir("minute_bars")
        writer = BcolzMinuteBarWriter(
            bcolz_dir,
            cls.calendar,
            cls.sessions[0],
            cls.sessions[-1],
            390,
        )

        def make_frames(session_specs):
            frames = []
            for session, price, volume in session_specs:
                minutes = cls.calendar.session_minutes(session)
                frames.append(
                    pd.DataFrame(
                        {
                            "open": np.full(len(minutes), price),
                            "high": np.full(len(minutes), price),
                            "low": np.full(len(minutes), price),
                            "close": np.full(len(minutes), price),
                            "volume": np.full(len(minutes), volume, dtype=np.uint32),
                        },
                        index=minutes,
                    )
                )
            return pd.concat(frames)

        # sid 1: no trade on day 0, trades on day 1, no trades on days 2-3.
        sid1_frame = make_frames(
            [
                (cls.sessions[0], np.nan, 0),
                (cls.sessions[1], 110.0, 500),
                (cls.sessions[2], np.nan, 0),
                (cls.sessions[3], np.nan, 0),
            ]
        )
        # sid 2: never trades across the entire range.
        sid2_frame = make_frames([(s, np.nan, 0) for s in cls.sessions])

        writer.write(iter([(1, sid1_frame), (2, sid2_frame)]))

        cls.minute_reader = BcolzMinuteBarReader(bcolz_dir)
        cls.session_reader = MinuteResampleSessionBarReader(
            cls.calendar,
            cls.minute_reader,
        )

        asset_db = cls.tmpdir.getpath("assets.sqlite")
        AssetDBWriter(asset_db).write(
            equities=pd.DataFrame(
                {
                    "symbol": ["TRAD", "NEVER"],
                    "asset_name": ["Traded", "Never"],
                    "start_date": [cls.sessions[0], cls.sessions[0]],
                    "end_date": [cls.sessions[-1], cls.sessions[-1]],
                    "exchange": ["NYSE", "NYSE"],
                },
                index=[1, 2],
            )
        )
        cls.asset_finder = AssetFinder(asset_db)

        adj_db = cls.tmpdir.getpath("adjustments.sqlite")
        SQLiteAdjustmentWriter(adj_db, pd.DatetimeIndex(cls.sessions), 390).write()
        cls.adjustment_reader = SQLiteAdjustmentReader(adj_db)

    def _make_data_portal(self):
        # Construct a fresh BcolzMinuteBarReader so cached lookup state does not
        # leak across assertions.
        minute_reader = BcolzMinuteBarReader(self.minute_reader._rootdir)
        session_reader = MinuteResampleSessionBarReader(
            self.calendar,
            minute_reader,
        )
        return DataPortal(
            self.asset_finder,
            self.calendar,
            first_trading_day=self.sessions[0],
            equity_daily_reader=session_reader,
            equity_minute_reader=minute_reader,
            adjustment_reader=self.adjustment_reader,
        )

    def test_get_last_traded_dt_returns_nat_when_underlying_returns_nat(self):
        exchange = ExchangeInfo("NYSE", "NYSE", "US")
        untraded = Equity(10, exchange, symbol="UNTR")
        unknown = Equity(999, exchange, symbol="UNK")

        first_trade_minute = self.calendar.session_first_minute(self.sessions[1])
        stub = _StubMinuteBarReader(
            calendar=self.calendar,
            first_trading_day=self.sessions[0],
            last_available_dt=self.calendar.session_close(self.sessions[-1]),
            last_traded_map={
                (untraded.sid, self.sessions[2]): first_trade_minute,
            },
        )
        session_reader = MinuteResampleSessionBarReader(self.calendar, stub)

        # Query before first trade: must return NaT (no future data leakage).
        assert pd.isnull(session_reader.get_last_traded_dt(untraded, self.sessions[0]))
        assert pd.isnull(session_reader.get_last_traded_dt(untraded, self.sessions[1]))

        # Unknown asset: underlying reader returns NaT, wrapper must preserve NaT.
        assert pd.isnull(session_reader.get_last_traded_dt(unknown, self.sessions[3]))

        # Query after trade: maps the traded minute to its session.
        assert (
            session_reader.get_last_traded_dt(untraded, self.sessions[2])
            == self.sessions[1]
        )

    def test_data_portal_spot_last_traded_with_bcolz_resampler(self):
        traded = self.asset_finder.retrieve_asset(1)
        never_traded = self.asset_finder.retrieve_asset(2)

        portal = self._make_data_portal()

        # Direct reader queries on BcolzMinuteBarReader-backed resampler.
        session_reader = portal._pricing_readers["daily"]
        assert pd.isnull(
            session_reader.get_last_traded_dt(never_traded, self.sessions[3])
        )
        assert pd.isnull(session_reader.get_last_traded_dt(traded, self.sessions[0]))

        # DataPortal spot 'last_traded' must return NaT rather than calendar.first_session.
        assert pd.isnull(
            portal.get_spot_value(traded, "last_traded", self.sessions[0], "daily")
        )
        assert pd.isnull(
            portal.get_spot_value(
                never_traded, "last_traded", self.sessions[3], "daily"
            )
        )

        # Once traded on sessions[1], querying at sessions[2] returns sessions[1].
        assert (
            portal.get_spot_value(traded, "last_traded", self.sessions[2], "daily")
            == self.sessions[1]
        )

    def test_data_portal_daily_history_from_minute_bars_with_leading_missing_bars(self):
        traded = self.asset_finder.retrieve_asset(1)
        never_traded = self.asset_finder.retrieve_asset(2)

        portal = self._make_data_portal()

        # DataPortal daily history synthesized from minute bars must not crash with
        # MinuteOutOfBounds on leading missing bars or untraded assets.
        traded_hist = portal.get_history_window(
            [traded],
            self.calendar.session_close(self.sessions[2]),
            3,
            "1d",
            "price",
            "minute",
        )
        expected_traded = pd.DataFrame(
            {traded: [np.nan, 110.0, 110.0]},
            index=self.sessions[:3],
        )
        pd.testing.assert_frame_equal(traded_hist, expected_traded)

        untraded_hist = portal.get_history_window(
            [never_traded],
            self.calendar.session_close(self.sessions[2]),
            3,
            "1d",
            "price",
            "minute",
        )
        expected_untraded = pd.DataFrame(
            {never_traded: [np.nan, np.nan, np.nan]},
            index=self.sessions[:3],
        )
        pd.testing.assert_frame_equal(untraded_hist, expected_untraded)
