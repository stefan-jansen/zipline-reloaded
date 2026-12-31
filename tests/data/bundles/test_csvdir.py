import pytest
import numpy as np
import pandas as pd
from os.path import (
    dirname,
    join,
    realpath,
)

from zipline import run_algorithm
from zipline.api import order, set_commission, set_slippage, symbol
from zipline.finance.commission import PerShare
from zipline.finance.slippage import FixedSlippage
from zipline.utils.calendar_utils import get_calendar

from zipline.data.bundles import ingest, load, bundles, register, unregister
from zipline.data.bundles.csvdir import csvdir_equities
from zipline.utils.functional import apply
from zipline.testing.github_actions import skip_on

TEST_RESOURCE_PATH = join(
    dirname(dirname(dirname(realpath(__file__)))),
    "resources",  # zipline_repo/tests
)


@pytest.mark.parametrize(
    "days",
    [
        [1, 2, 4, 5, 8],
        [1, 2, 2, 5, 8],
        [1, 2, 3, 5, 8],
    ],
    ids=["holiday", "duplicate", "valid"],
)
def test_daily_ingest_validates_session_dates(tmp_path, days):
    calendar = get_calendar("XNYS")
    sessions = calendar.sessions_in_range("2019-07-01", "2019-07-08")
    # July 4 is a holiday. Replacing July 3 with it or another July 2
    # preserves the row count but would assign the third price to July 3.
    prices = [10, 11, 44, 15, 18]
    frame = pd.DataFrame(
        {field: prices for field in ("open", "high", "low", "close")},
        index=pd.to_datetime([f"2019-07-{day:02d}" for day in days]),
    )
    frame["volume"] = 100000
    frame["dividend"] = 0.0
    frame["split"] = 1.0
    csvdir = tmp_path / "csv"
    (csvdir / "daily").mkdir(parents=True)
    frame.to_csv(csvdir / "daily" / "TRADE.csv", index_label="date")
    environ = {"ZIPLINE_ROOT": str(tmp_path / "zipline")}
    name = "daily-session-dates"
    register(
        name,
        csvdir_equities(["daily"], str(csvdir)),
        calendar_name="XNYS",
        start_session=sessions[0],
        end_session=sessions[-1],
    )
    try:
        if 3 not in days:
            with pytest.raises(AssertionError, match="Missing sessions:.*2019-07-03"):
                ingest(name, environ=environ)
        else:
            ingest(name, environ=environ)
            bundle = load(name, environ=environ)
            asset = bundle.asset_finder.lookup_symbol("TRADE", sessions[0])
            reader = bundle.equity_daily_bar_reader
            assert reader.get_value(asset.sid, sessions[2], "close") == 44
            (close,) = reader.load_raw_arrays(
                ["close"], sessions[0], sessions[2], [asset]
            )
            np.testing.assert_array_equal(close[:, 0], [10, 11, 44])
    finally:
        unregister(name)


@pytest.mark.parametrize("split_marks", ["first", "every", "conflicting-ratios"])
def test_minute_ingest_handles_session_splits(tmp_path, split_marks):
    calendar = get_calendar("XNYS")
    sessions = calendar.sessions_in_range("2016-01-04", "2016-01-08")
    split_session = sessions[2]
    minutes = calendar.sessions_minutes(sessions[0], sessions[-1])
    days = minutes.tz_localize(None).normalize()
    prices = np.where(days < split_session, 100.0, 50.0)
    frame = pd.DataFrame(
        {field: prices for field in ("open", "high", "low", "close")},
        index=minutes.tz_localize(None),
    )
    frame["volume"] = 100000
    frame["dividend"] = 0.0
    frame["split"] = 1.0
    split_minutes = frame.index[days == split_session]
    if split_marks == "conflicting-ratios":
        frame.loc[split_minutes[:2], "split"] = [3.0, 2.0]
    else:
        marked = split_minutes if split_marks == "every" else split_minutes[:1]
        frame.loc[marked, "split"] = 2.0
    csvdir = tmp_path / "csv"
    (csvdir / "minute").mkdir(parents=True)
    frame.to_csv(csvdir / "minute" / "TRADE.csv", index_label="date")
    environ = {"ZIPLINE_ROOT": str(tmp_path / "zipline")}
    name = "minute-split"
    register(
        name,
        csvdir_equities(["minute"], str(csvdir)),
        calendar_name="XNYS",
        start_session=sessions[0],
        end_session=sessions[-1],
    )

    def initialize(context):
        context.ordered = False
        set_commission(us_equities=PerShare(cost=0, min_trade_cost=0))
        set_slippage(us_equities=FixedSlippage(0))

    def handle_data(context, data):
        if not context.ordered:
            order(symbol("TRADE"), 100)
            context.ordered = True

    try:
        if split_marks == "conflicting-ratios":
            with pytest.raises(ValueError, match="Conflicting minute split ratios"):
                ingest(name, environ=environ)
            return
        ingest(name, environ=environ)
        perf = run_algorithm(
            start=sessions[0],
            end=sessions[-1],
            initialize=initialize,
            handle_data=handle_data,
            capital_base=20000,
            bundle=name,
            environ=environ,
            data_frequency="minute",
            default_extension=False,
            trading_calendar=calendar,
            benchmark_returns=pd.Series(0.0, index=sessions),
        )
    finally:
        unregister(name)

    amounts = [positions[0]["amount"] for positions in perf.positions]
    assert amounts == [100, 100, 200, 200, 200]
    np.testing.assert_allclose(perf.portfolio_value, 20000)


class TestCSVDIRBundle:
    symbols = "AAPL", "IBM", "KO", "MSFT"
    asset_start = pd.Timestamp("2012-01-03")
    asset_end = pd.Timestamp("2014-12-31")
    bundle = bundles["csvdir"]
    calendar = get_calendar(bundle.calendar_name)
    start_date = calendar.first_session
    end_date = calendar.last_session
    api_key = "ayylmao"
    columns = "open", "high", "low", "close", "volume"

    def _expected_data(self, asset_finder):
        sids = {
            symbol: asset_finder.lookup_symbol(
                symbol,
                self.asset_start,
            ).sid
            for symbol in self.symbols
        }

        def per_symbol(symbol):
            df = pd.read_csv(
                join(
                    TEST_RESOURCE_PATH,
                    "csvdir_samples",
                    "csvdir",
                    "daily",
                    symbol + ".csv.gz",
                ),
                parse_dates=["date"],
                index_col="date",
                usecols=[
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "date",
                    "dividend",
                    "split",
                ],
                na_values=["NA"],
            )
            df["sid"] = sids[symbol]
            return df

        all_ = (
            pd.concat(map(per_symbol, self.symbols))
            .set_index("sid", append=True)
            .unstack()
        )

        # fancy list comprehension with statements
        @list
        @apply
        def pricing():
            for column in self.columns:
                vs = all_[column].values
                if column == "volume":
                    vs = np.nan_to_num(vs)
                yield vs

        adjustments = [
            [
                5572,
                5576,
                5595,
                5634,
                5639,
                5659,
                5698,
                5699,
                5701,
                5702,
                5722,
                5760,
                5764,
                5774,
                5821,
                5822,
                5829,
                5845,
                5884,
                5885,
                5888,
                5908,
                5947,
                5948,
                5951,
                5972,
                6011,
                6020,
                6026,
                6073,
                6080,
                6096,
                6135,
                6136,
                6139,
                6157,
                6160,
                6198,
                6199,
                6207,
                6223,
                6263,
                6271,
                6277,
            ],
            [
                5572,
                5576,
                5595,
                5634,
                5639,
                5659,
                5698,
                5699,
                5701,
                5702,
                5722,
                5760,
                5764,
                5774,
                5821,
                5822,
                5829,
                5845,
                5884,
                5885,
                5888,
                5908,
                5947,
                5948,
                5951,
                5972,
                6011,
                6020,
                6026,
                6073,
                6080,
                6096,
                6135,
                6136,
                6139,
                6157,
                6160,
                6198,
                6199,
                6207,
                6223,
                6263,
                6271,
                6277,
            ],
            [
                5572,
                5576,
                5595,
                5634,
                5639,
                5659,
                5698,
                5699,
                5701,
                5702,
                5722,
                5760,
                5764,
                5774,
                5821,
                5822,
                5829,
                5845,
                5884,
                5885,
                5888,
                5908,
                5947,
                5948,
                5951,
                5972,
                6011,
                6020,
                6026,
                6073,
                6080,
                6096,
                6135,
                6136,
                6139,
                6157,
                6160,
                6198,
                6199,
                6207,
                6223,
                6263,
                6271,
                6277,
            ],
            [
                5572,
                5576,
                5595,
                5634,
                5639,
                5659,
                5698,
                5699,
                5701,
                5702,
                5722,
                5760,
                5764,
                5774,
                5821,
                5822,
                5829,
                5845,
                5884,
                5885,
                5888,
                5908,
                5947,
                5948,
                5951,
                5972,
                6011,
                6020,
                6026,
                6073,
                6080,
                6096,
                6135,
                6136,
                6139,
                6157,
                6160,
                6198,
                6199,
                6207,
                6223,
                6263,
                6271,
                6277,
            ],
            [5701, 6157],
        ]

        return pricing, adjustments

    @skip_on(PermissionError)
    def test_bundle(self):
        environ = {
            "CSVDIR": join(
                TEST_RESOURCE_PATH,
                "csvdir_samples",
                "csvdir",
            ),
        }

        ingest("csvdir", environ=environ)
        bundle = load("csvdir", environ=environ)
        sids = 0, 1, 2, 3
        assert set(bundle.asset_finder.sids) == set(sids)

        for equity in bundle.asset_finder.retrieve_all(sids):
            assert equity.start_date == self.asset_start, equity
            assert equity.end_date == self.asset_end, equity

        sessions = self.calendar.sessions
        actual = bundle.equity_daily_bar_reader.load_raw_arrays(
            self.columns,
            sessions[sessions.get_indexer([self.asset_start], "bfill")[0]],
            sessions[sessions.get_indexer([self.asset_end], "ffill")[0]],
            sids,
        )

        expected_pricing, expected_adjustments = self._expected_data(
            bundle.asset_finder,
        )
        np.testing.assert_array_almost_equal(actual, expected_pricing, decimal=2)

        adjs_for_cols = bundle.adjustment_reader.load_pricing_adjustments(
            self.columns,
            sessions,
            pd.Index(sids),
        )
        assert [sorted(adj.keys()) for adj in adjs_for_cols] == expected_adjustments


@pytest.mark.parametrize(
    "symbols, n_events",
    [
        # Columns present everywhere but no split or dividend events at all. This is the
        # case where the empty per-symbol frames used to turn the result into object dtype.
        (("AAA",), 0),
        (("AAA", "BBB"), 1),
        (("BBB", "AAA"), 1),
    ],
)
def test_pricing_iter_keeps_dtypes_when_a_file_has_no_splits_or_dividends(
    tmp_path, symbols, n_events
):
    # AAA has split and dividend columns but no events, BBB has one of each.
    from zipline.data.bundles.csvdir import _empty_divs_splits, _pricing_iter

    header = "date,open,high,low,close,volume,dividend,split\n"
    (tmp_path / "AAA.csv").write_text(
        header + "2020-01-02,1,1,1,1,100,0.0,1.0\n2020-01-03,1,1,1,1,100,0.0,1.0\n"
    )
    (tmp_path / "BBB.csv").write_text(
        header + "2020-01-02,1,1,1,1,100,0.0,1.0\n2020-01-03,1,1,1,1,100,0.5,2.0\n"
    )
    metadata = pd.DataFrame(
        np.empty(
            len(symbols),
            dtype=[
                ("start_date", "datetime64[ns]"),
                ("end_date", "datetime64[ns]"),
                ("auto_close_date", "datetime64[ns]"),
                ("symbol", "object"),
            ],
        )
    )
    divs_splits = _empty_divs_splits()

    list(_pricing_iter(str(tmp_path), list(symbols), metadata, divs_splits, False))

    splits, divs = divs_splits["splits"], divs_splits["divs"]
    assert splits["effective_date"].dtype == "datetime64[ns]"
    assert splits["ratio"].dtype == "float64"
    for column in ("ex_date", "record_date", "declared_date", "pay_date"):
        assert divs[column].dtype == "datetime64[ns]"
    assert divs["amount"].dtype == "float64"
    assert len(splits) == n_events
    assert len(divs) == n_events
