import warnings

import numpy as np
import pandas as pd
from parameterized import parameterized

from zipline.pipeline import Pipeline
from zipline.pipeline.data import EquityPricing
from zipline.pipeline.domain import EquitySessionDomain
from zipline.pipeline.engine import SimplePipelineEngine
from zipline.pipeline.factors import EWMA, EWMSTD
from zipline.pipeline.loaders.frame import DataFrameLoader
from zipline.testing.fixtures import (
    WithAssetFinder,
    WithTradingCalendars,
    ZiplineTestCase,
)


class TestExponentialWeightedFactors(
    WithAssetFinder,
    WithTradingCalendars,
    ZiplineTestCase,
):
    ASSET_FINDER_EQUITY_SIDS = 1, 2, 3, 4
    START_DATE = pd.Timestamp("2020-01-02")
    END_DATE = pd.Timestamp("2020-01-25")

    @classmethod
    def init_class_fixtures(cls):
        super().init_class_fixtures()
        day = cls.trading_calendar.day
        cls.dates = pd.date_range("2020-01-02", "2020-01-15", freq=day, tz="UTC")
        sids = cls.asset_finder.retrieve_all(cls.ASSET_FINDER_EQUITY_SIDS)

        # Column 0: complete series
        # Column 1: interior NaNs
        # Column 2: leading NaNs and a window with only a single valid observation
        # Column 3: all NaNs
        data = np.array(
            [
                [10.0, 10.0, np.nan, np.nan],
                [11.0, np.nan, np.nan, np.nan],
                [12.5, 13.0, 20.0, np.nan],
                [11.5, 12.0, np.nan, np.nan],
                [14.0, np.nan, np.nan, np.nan],
                [13.0, 15.0, 24.0, np.nan],
                [15.5, 16.0, 25.0, np.nan],
                [14.5, np.nan, 26.0, np.nan],
                [16.0, 18.0, np.nan, np.nan],
            ],
            dtype=float,
        )
        cls.raw_data = pd.DataFrame(
            data,
            index=cls.dates[: len(data)],
            columns=sids,
        )
        loader = DataFrameLoader(EquityPricing.close, cls.raw_data)
        cls.engine = SimplePipelineEngine(
            lambda c: loader,
            cls.asset_finder,
            default_domain=EquitySessionDomain(cls.dates[: len(data)], "??"),
        )

    @staticmethod
    def _expected_ewm(raw_data, window_length, decay_rate, stat):
        alpha = 1.0 - decay_rate
        span = (2.0 / alpha) - 1.0

        def _apply(subarray):
            ewm = pd.DataFrame(subarray).ewm(span=span)
            if stat == "mean":
                return ewm.mean().iloc[-1, 0]
            return ewm.std().iloc[-1, 0]

        return raw_data.rolling(window_length, min_periods=1).apply(_apply)[
            window_length:
        ]

    @parameterized.expand([(0.25,), (0.5,), (0.75,)])
    def test_ewmstd_window_length_1_no_runtime_warning(self, decay_rate):
        factor_ewma = EWMA(
            inputs=(EquityPricing.close,),
            window_length=1,
            decay_rate=decay_rate,
        )
        factor_ewmstd = EWMSTD(
            inputs=(EquityPricing.close,),
            window_length=1,
            decay_rate=decay_rate,
        )

        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            results = self.engine.run_pipeline(
                Pipeline(columns={"ewma": factor_ewma, "ewmstd": factor_ewmstd}),
                self.dates[1],
                self.dates[5],
            )

        ewma_result = results["ewma"].unstack()
        ewmstd_result = results["ewmstd"].unstack()

        pd.testing.assert_frame_equal(ewma_result, self.raw_data.iloc[1:6])
        assert ewmstd_result.isna().all().all()

    @parameterized.expand(
        [
            (2, 0.25),
            (2, 0.5),
            (3, 0.5),
            (3, 0.75),
            (4, 0.25),
        ]
    )
    def test_ewma_and_ewmstd_ignore_missing_observations(
        self, window_length, decay_rate
    ):
        ewma = EWMA(
            inputs=(EquityPricing.close,),
            window_length=window_length,
            decay_rate=decay_rate,
        )
        ewmstd = EWMSTD(
            inputs=(EquityPricing.close,),
            window_length=window_length,
            decay_rate=decay_rate,
        )

        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            results = self.engine.run_pipeline(
                Pipeline(columns={"ewma": ewma, "ewmstd": ewmstd}),
                self.dates[window_length],
                self.dates[len(self.raw_data) - 1],
            )

        ewma_result = results["ewma"].unstack()
        ewmstd_result = results["ewmstd"].unstack()

        ewma_expected = self._expected_ewm(
            self.raw_data, window_length, decay_rate, "mean"
        )
        ewmstd_expected = self._expected_ewm(
            self.raw_data, window_length, decay_rate, "std"
        )

        pd.testing.assert_frame_equal(ewma_result, ewma_expected)
        pd.testing.assert_frame_equal(ewmstd_result, ewmstd_expected)

    @parameterized.expand(
        [
            ("ewma_neg2", EWMA, -2.0),
            ("ewma_neg1", EWMA, -1.0),
            ("ewma_neg_half", EWMA, -0.5),
            ("ewma_zero", EWMA, 0.0),
            ("ewma_nan", EWMA, float("nan")),
            ("ewmstd_neg1", EWMSTD, -1.0),
            ("ewmstd_neg_half", EWMSTD, -0.5),
            ("ewmstd_zero", EWMSTD, 0.0),
            ("ewmstd_nan", EWMSTD, float("nan")),
        ]
    )
    def test_from_center_of_mass_rejects_non_positive_and_nan(
        self, _name, factor_cls, bad_com
    ):
        with self.assertRaisesRegex(ValueError, "center_of_mass"):
            factor_cls.from_center_of_mass(
                inputs=(EquityPricing.close,),
                window_length=5,
                center_of_mass=bad_com,
            )

    @parameterized.expand([("ewma", EWMA), ("ewmstd", EWMSTD)])
    def test_from_center_of_mass_rejects_non_numeric(self, _name, factor_cls):
        with self.assertRaisesRegex(TypeError, "expected a value of type Number"):
            factor_cls.from_center_of_mass(
                inputs=(EquityPricing.close,),
                window_length=5,
                center_of_mass="5",
            )

    @parameterized.expand(
        [
            ("ewma_neg", EWMA, -3.0),
            ("ewma_zero", EWMA, 0.0),
            ("ewma_nan", EWMA, float("nan")),
            ("ewmstd_neg", EWMSTD, -3.0),
            ("ewmstd_zero", EWMSTD, 0.0),
            ("ewmstd_nan", EWMSTD, float("nan")),
        ]
    )
    def test_from_halflife_rejects_non_positive_and_names_halflife(
        self, _name, factor_cls, bad_halflife
    ):
        with self.assertRaisesRegex(ValueError, "`halflife` must be a positive number"):
            factor_cls.from_halflife(
                inputs=(EquityPricing.close,),
                window_length=5,
                halflife=bad_halflife,
            )

    @parameterized.expand(
        [
            ("ewma_neg", EWMA, -2.0),
            ("ewma_zero", EWMA, 0.0),
            ("ewma_one", EWMA, 1.0),
            ("ewma_nan", EWMA, float("nan")),
            ("ewmstd_one", EWMSTD, 1.0),
            ("ewmstd_nan", EWMSTD, float("nan")),
        ]
    )
    def test_from_span_rejects_invalid_span(self, _name, factor_cls, bad_span):
        with self.assertRaisesRegex(ValueError, "`span`"):
            factor_cls.from_span(
                inputs=(EquityPricing.close,),
                window_length=5,
                span=bad_span,
            )

    @parameterized.expand(
        [
            ("ewma_neg", EWMA, -0.5),
            ("ewma_zero", EWMA, 0.0),
            ("ewma_gt1", EWMA, 1.5),
            ("ewma_nan", EWMA, float("nan")),
            ("ewmstd_neg", EWMSTD, -0.5),
            ("ewmstd_zero", EWMSTD, 0.0),
            ("ewmstd_gt1", EWMSTD, 1.5),
            ("ewmstd_nan", EWMSTD, float("nan")),
        ]
    )
    def test_direct_decay_rate_validation(self, _name, factor_cls, bad_decay):
        with self.assertRaisesRegex(ValueError, "decay_rate"):
            factor_cls(
                inputs=(EquityPricing.close,),
                window_length=5,
                decay_rate=bad_decay,
            )

    @parameterized.expand(
        [
            ("ewma_str", EWMA, "0.5"),
            ("ewma_none", EWMA, None),
            ("ewma_bool", EWMA, True),
            ("ewmstd_str", EWMSTD, "0.5"),
            ("ewmstd_none", EWMSTD, None),
            ("ewmstd_bool", EWMSTD, True),
        ]
    )
    def test_direct_decay_rate_rejects_non_numeric_or_bool(
        self, _name, factor_cls, bad_decay
    ):
        with self.assertRaisesRegex(TypeError, "decay_rate"):
            factor_cls(
                inputs=(EquityPricing.close,),
                window_length=5,
                decay_rate=bad_decay,
            )
