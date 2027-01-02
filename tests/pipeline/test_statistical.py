"""Tests for statistical pipeline terms."""

import re

import numpy as np
import pandas as pd
import pytest
from empyrical.stats import beta_aligned as empyrical_beta
from pandas.testing import assert_frame_equal
from scipy.stats import linregress, pearsonr, spearmanr

import zipline.testing.fixtures as zf
from zipline.assets import Equity, ExchangeInfo
from zipline.errors import IncompatibleTerms, NonExistentAssetInTimeFrame
from zipline.pipeline import CustomFactor, Pipeline
from zipline.pipeline.data import EquityPricing, USEquityPricing
from zipline.pipeline.data.testing import TestingDataSet
from zipline.pipeline.domain import US_EQUITIES
from zipline.pipeline.engine import SimplePipelineEngine
from zipline.pipeline.factors import (
    Returns,
    RollingLinearRegressionOfReturns,
    RollingPearsonOfReturns,
    RollingSpearmanOfReturns,
    SimpleBeta,
)
from zipline.pipeline.factors.statistical import (
    RollingLinearRegression,
    RollingSpearman,
    vectorized_beta,
    vectorized_pearson_r,
)
from zipline.pipeline.loaders.frame import DataFrameLoader
from zipline.pipeline.sentinels import NotSpecified
from zipline.testing import (
    AssetID,
    AssetIDPlusDay,
    check_arrays,
    make_alternating_boolean_array,
    make_cascading_boolean_array,
    parameter_space,
)
from zipline.testing.predicates import assert_equal
from zipline.utils.calendar_utils import get_calendar
from zipline.utils.numpy_utils import (
    as_column,
    bool_dtype,
    datetime64ns_dtype,
    float64_dtype,
)


@pytest.fixture(scope="class")
def set_test_statistical_built_ins(request, with_trading_calendars, with_asset_finder):
    """
    Fixture setting up test data and pipeline engine for statistical tests.
    """
    from zipline.pipeline.loaders.testing import make_seeded_random_loader
    from zipline.testing import (
        make_alternating_boolean_array,
        make_cascading_boolean_array,
    )

    # Set up dates using actual trading calendar
    trading_calendar = get_calendar("NYSE")
    # Use a wider date range to ensure enough historical data for regression tests
    # that need windows of up to 10 days
    all_sessions = trading_calendar.sessions_in_range(
        pd.Timestamp("2015-01-05"), pd.Timestamp("2015-03-31")
    )

    sids = [1, 2, 3]
    # Use later indices to ensure we have enough historical data
    start_date_index = 20  # Increased from 10 to ensure enough history
    end_date_index = 24  # Adjusted accordingly

    # Ensure we have enough trading days
    if len(all_sessions) <= end_date_index:
        # Extend the range further if needed
        all_sessions = trading_calendar.sessions_in_range(
            pd.Timestamp("2014-12-01"), pd.Timestamp("2015-04-30")
        )

    request.cls.dates = dates = all_sessions
    request.cls.start_date_index = start_date_index
    request.cls.end_date_index = end_date_index
    request.cls.pipeline_start_date = dates[start_date_index]
    request.cls.pipeline_end_date = dates[end_date_index]
    request.cls.num_days = end_date_index - start_date_index + 1

    # Set up asset finder with original symbols for compatibility
    request.cls.asset_finder = with_asset_finder(
        equities=pd.DataFrame(
            {
                "sid": sids,
                "symbol": ["A", "B", "C"],  # Use original symbols
                "start_date": dates[0],
                "end_date": dates[-1],
                "exchange": "NYSE",
            }
        ),
        exchanges=pd.DataFrame({"exchange": ["NYSE"], "country_code": "US"}),
    )

    request.cls.assets = assets = request.cls.asset_finder.retrieve_all(sids)
    request.cls.my_asset_column = my_asset_column = 0
    request.cls.my_asset = assets[my_asset_column]
    request.cls.num_assets = num_assets = len(assets)

    # Create test data
    request.cls.raw_data = raw_data = pd.DataFrame(
        data=np.arange(len(dates) * len(sids), dtype=float64_dtype).reshape(
            len(dates),
            len(sids),
        ),
        index=dates,
        columns=assets,
    )

    # Set up loaders - both for USEquityPricing and TestingDataSet
    close_loader = DataFrameLoader(USEquityPricing.close, raw_data)

    # Create seeded random loader for TestingDataSet
    seeded_loader = make_seeded_random_loader(
        seed=42,  # Fixed seed for reproducibility
        dates=dates,
        sids=sids,
        columns=TestingDataSet.columns,
    )

    # Import EquityPricing to handle specialized columns
    from zipline.pipeline.data import EquityPricing

    # Create a get_loader function that handles both types
    def get_loader(column):
        # Handle specialized columns by comparing unspecialized versions
        if hasattr(column, "unspecialize"):
            unspecialized = column.unspecialize()
        else:
            unspecialized = column

        # Check for close column from either USEquityPricing or EquityPricing
        # This handles both specialized and unspecialized columns
        if (
            unspecialized == USEquityPricing.close
            or unspecialized == EquityPricing.close
            or column == USEquityPricing.close
            or column == EquityPricing.close
            or (
                hasattr(unspecialized, "name")
                and unspecialized.name == "close"
                and hasattr(unspecialized, "dataset")
                and unspecialized.dataset.__name__
                in ("EquityPricing", "USEquityPricing")
            )
            or (
                hasattr(column, "name")
                and column.name == "close"
                and hasattr(column, "dataset")
                and column.dataset.__name__ in ("EquityPricing", "USEquityPricing")
            )
            or str(column).startswith("EquityPricing")
            or str(column).startswith("USEquityPricing")
        ):
            return close_loader
        elif hasattr(column, "dataset") and column.dataset == TestingDataSet:
            return seeded_loader
        else:
            # Fallback - try to return the seeded loader for any unknown columns
            return seeded_loader

    request.cls.run_pipeline = SimplePipelineEngine(
        get_loader,
        request.cls.asset_finder,
        default_domain=US_EQUITIES,
    ).run_pipeline

    # Set up mask data
    from zipline.testing import AssetIDPlusDay

    request.cls.cascading_mask = AssetIDPlusDay() < (
        sids[-1] + dates[start_date_index].day
    )
    request.cls.expected_cascading_mask_result = make_cascading_boolean_array(
        shape=(request.cls.num_days, num_assets),
    )
    request.cls.alternating_mask = (AssetIDPlusDay() % 2).eq(0)
    request.cls.expected_alternating_mask_result = make_alternating_boolean_array(
        shape=(request.cls.num_days, num_assets),
    )
    request.cls.expected_no_mask_result = np.full(
        shape=(request.cls.num_days, num_assets),
        fill_value=True,
        dtype=bool_dtype,
    )


@pytest.mark.usefixtures("set_test_statistical_built_ins")
class TestStatisticalBuiltIns:
    @pytest.mark.parametrize("returns_length", [2, 3])
    @pytest.mark.parametrize("correlation_length", [3, 4])
    def test_correlation_factors(self, returns_length, correlation_length):
        """Tests for the built-in factors `RollingPearsonOfReturns` and
        `RollingSpearmanOfReturns`.
        """
        assets = self.assets
        my_asset = self.my_asset
        my_asset_column = self.my_asset_column
        dates = self.dates
        start_date = self.pipeline_start_date
        end_date = self.pipeline_end_date
        start_date_index = self.start_date_index
        end_date_index = self.end_date_index
        num_days = self.num_days
        run_pipeline = self.run_pipeline

        returns = Returns(window_length=returns_length)
        masks = (self.cascading_mask, self.alternating_mask, NotSpecified)
        expected_mask_results = (
            self.expected_cascading_mask_result,
            self.expected_alternating_mask_result,
            self.expected_no_mask_result,
        )

        for mask, expected_mask in zip(masks, expected_mask_results, strict=False):
            pearson_factor = RollingPearsonOfReturns(
                target=my_asset,
                returns_length=returns_length,
                correlation_length=correlation_length,
                mask=mask,
            )
            spearman_factor = RollingSpearmanOfReturns(
                target=my_asset,
                returns_length=returns_length,
                correlation_length=correlation_length,
                mask=mask,
            )

            columns = {
                "pearson_factor": pearson_factor,
                "spearman_factor": spearman_factor,
            }
            pipeline = Pipeline(columns=columns)
            if mask is not NotSpecified:
                pipeline.add(mask, "mask")

            results = run_pipeline(pipeline, start_date, end_date)
            pearson_results = results["pearson_factor"].unstack()
            spearman_results = results["spearman_factor"].unstack()
            if mask is not NotSpecified:
                mask_results = results["mask"].unstack()
                check_arrays(mask_results.values, expected_mask)

            # Run a separate pipeline that calculates returns starting
            # (correlation_length - 1) days prior to our start date. This is
            # because we need (correlation_length - 1) extra days of returns to
            # compute our expected correlations.
            results = run_pipeline(
                Pipeline(columns={"returns": returns}),
                dates[start_date_index - (correlation_length - 1)],
                dates[end_date_index],
            )
            returns_results = results["returns"].unstack()

            # On each day, calculate the expected correlation coefficients
            # between the asset we are interested in and each other asset. Each
            # correlation is calculated over `correlation_length` days.
            expected_pearson_results = np.full_like(pearson_results, np.nan)
            expected_spearman_results = np.full_like(spearman_results, np.nan)
            for day in range(num_days):
                todays_returns = returns_results.iloc[day : day + correlation_length]
                my_asset_returns = todays_returns.iloc[:, my_asset_column]
                for asset, other_asset_returns in todays_returns.items():
                    asset_column = int(asset) - 1
                    expected_pearson_results[day, asset_column] = pearsonr(
                        my_asset_returns,
                        other_asset_returns,
                    )[0]
                    expected_spearman_results[day, asset_column] = spearmanr(
                        my_asset_returns,
                        other_asset_returns,
                    )[0]

            expected_pearson_results = pd.DataFrame(
                data=np.where(expected_mask, expected_pearson_results, np.nan),
                index=dates[start_date_index : end_date_index + 1],
                columns=assets,
            )
            assert_frame_equal(pearson_results, expected_pearson_results)

            expected_spearman_results = pd.DataFrame(
                data=np.where(expected_mask, expected_spearman_results, np.nan),
                index=dates[start_date_index : end_date_index + 1],
                columns=assets,
            )
            assert_frame_equal(spearman_results, expected_spearman_results)

    @pytest.mark.parametrize("returns_length", [2, 3])
    @pytest.mark.parametrize("regression_length", [3, 4])
    def test_regression_of_returns_factor(self, returns_length, regression_length):
        """Tests for the built-in factor `RollingLinearRegressionOfReturns`."""
        assets = self.assets
        my_asset = self.my_asset
        my_asset_column = self.my_asset_column
        dates = self.dates
        start_date = self.pipeline_start_date
        end_date = self.pipeline_end_date
        start_date_index = self.start_date_index
        end_date_index = self.end_date_index
        num_days = self.num_days
        run_pipeline = self.run_pipeline

        # The order of these is meant to align with the output of `linregress`.
        outputs = ["beta", "alpha", "r_value", "p_value", "stderr"]

        returns = Returns(window_length=returns_length)
        masks = self.cascading_mask, self.alternating_mask, NotSpecified
        expected_mask_results = (
            self.expected_cascading_mask_result,
            self.expected_alternating_mask_result,
            self.expected_no_mask_result,
        )

        for mask, expected_mask in zip(masks, expected_mask_results, strict=False):
            regression_factor = RollingLinearRegressionOfReturns(
                target=my_asset,
                returns_length=returns_length,
                regression_length=regression_length,
                mask=mask,
            )

            columns = {output: getattr(regression_factor, output) for output in outputs}
            pipeline = Pipeline(columns=columns)
            if mask is not NotSpecified:
                pipeline.add(mask, "mask")

            results = run_pipeline(pipeline, start_date, end_date)
            if mask is not NotSpecified:
                mask_results = results["mask"].unstack()
                check_arrays(mask_results.values, expected_mask)

            output_results = {}
            expected_output_results = {}
            for output in outputs:
                output_results[output] = results[output].unstack()
                expected_output_results[output] = np.full_like(
                    output_results[output],
                    np.nan,
                )

            # Run a separate pipeline that calculates returns starting
            # (regression_length - 1) days prior to our start date. This is
            # because we need (regression_length - 1) extra days of returns to
            # compute our expected regressions.
            results = run_pipeline(
                Pipeline(columns={"returns": returns}),
                dates[start_date_index - (regression_length - 1)],
                dates[end_date_index],
            )
            returns_results = results["returns"].unstack()

            # On each day, calculate the expected regression results for Y ~ X
            # where Y is the asset we are interested in and X is each other
            # asset. Each regression is calculated over `regression_length`
            # days of data.
            for day in range(num_days):
                todays_returns = returns_results.iloc[day : day + regression_length]
                my_asset_returns = todays_returns.iloc[:, my_asset_column]
                for asset, other_asset_returns in todays_returns.items():
                    asset_column = int(asset) - 1
                    expected_regression_results = linregress(
                        my_asset_returns,
                        other_asset_returns,
                    )
                    for i, output in enumerate(outputs):
                        expected_output_results[output][day, asset_column] = (
                            expected_regression_results[i]
                        )

            for output in outputs:
                output_result = output_results[output]
                expected_output_result = pd.DataFrame(
                    np.where(expected_mask, expected_output_results[output], np.nan),
                    index=dates[start_date_index : end_date_index + 1],
                    columns=assets,
                )
                assert_frame_equal(output_result, expected_output_result)

    def test_simple_beta_matches_regression(self):
        run_pipeline = self.run_pipeline
        simple_beta = SimpleBeta(target=self.my_asset, regression_length=10)
        complex_beta = RollingLinearRegressionOfReturns(
            target=self.my_asset,
            returns_length=2,
            regression_length=10,
        ).beta
        pipe = Pipeline({"simple": simple_beta, "complex": complex_beta})
        results = run_pipeline(
            pipe,
            self.pipeline_start_date,
            self.pipeline_end_date,
        )
        assert_equal(results["simple"], results["complex"], check_names=False)

    def test_simple_beta_allowed_missing_calculation(self):
        for percentage, expected in [
            (0.651, 65),
            (0.659, 65),
            (0.66, 66),
            (0.0, 0),
            (1.0, 100),
        ]:
            beta = SimpleBeta(
                target=self.my_asset,
                regression_length=100,
                allowed_missing_percentage=percentage,
            )
            assert beta.params["allowed_missing_count"] == expected

    def test_correlation_and_regression_with_bad_asset(self):
        """Test that `RollingPearsonOfReturns`, `RollingSpearmanOfReturns` and
        `RollingLinearRegressionOfReturns` raise the proper exception when
        given a nonexistent target asset.
        """
        my_asset = Equity(
            0,
            exchange_info=ExchangeInfo("TEST", "TEST FULL", "US"),
        )
        start_date = self.pipeline_start_date
        end_date = self.pipeline_end_date
        run_pipeline = self.run_pipeline

        # This filter is arbitrary; the important thing is that we test each
        # factor both with and without a specified mask.
        my_asset_filter = AssetID().eq(1)

        for mask in (NotSpecified, my_asset_filter):
            pearson_factor = RollingPearsonOfReturns(
                target=my_asset,
                returns_length=3,
                correlation_length=3,
                mask=mask,
            )
            spearman_factor = RollingSpearmanOfReturns(
                target=my_asset,
                returns_length=3,
                correlation_length=3,
                mask=mask,
            )
            regression_factor = RollingLinearRegressionOfReturns(
                target=my_asset,
                returns_length=3,
                regression_length=3,
                mask=mask,
            )

            with pytest.raises(NonExistentAssetInTimeFrame):
                run_pipeline(
                    Pipeline(columns={"pearson_factor": pearson_factor}),
                    start_date,
                    end_date,
                )
            with pytest.raises(NonExistentAssetInTimeFrame):
                run_pipeline(
                    Pipeline(columns={"spearman_factor": spearman_factor}),
                    start_date,
                    end_date,
                )
            with pytest.raises(NonExistentAssetInTimeFrame):
                run_pipeline(
                    Pipeline(columns={"regression_factor": regression_factor}),
                    start_date,
                    end_date,
                )

    def test_require_length_greater_than_one(self):
        my_asset = Equity(
            0,
            exchange_info=ExchangeInfo("TEST", "TEST FULL", "US"),
        )

        with pytest.raises(ValueError):
            RollingPearsonOfReturns(
                target=my_asset,
                returns_length=3,
                correlation_length=1,
            )

        with pytest.raises(ValueError):
            RollingSpearmanOfReturns(
                target=my_asset,
                returns_length=3,
                correlation_length=1,
            )

        with pytest.raises(ValueError):
            RollingLinearRegressionOfReturns(
                target=my_asset,
                returns_length=3,
                regression_length=1,
            )

    def test_simple_beta_input_validation(self):
        expected = (
            "SimpleBeta() expected a value of type"
            " Asset for argument 'target',"
            " but got str instead."
        )
        with pytest.raises(TypeError, match=re.escape(expected)):
            SimpleBeta(
                target="SPY",
                regression_length=100,
                allowed_missing_percentage=0.5,
            )

        expected = (
            "SimpleBeta() expected a value greater than or equal to 3"
            " for argument 'regression_length', but got 1 instead."
        )
        with pytest.raises(ValueError, match=re.escape(expected)):
            SimpleBeta(
                target=self.my_asset,
                regression_length=1,
                allowed_missing_percentage=0.5,
            )

        expected = (
            "SimpleBeta() expected a value inclusively between 0.0 and 1.0 "
            "for argument 'allowed_missing_percentage', but got 50 instead."
        )
        with pytest.raises(ValueError, match=re.escape(expected)):
            SimpleBeta(
                target=self.my_asset,
                regression_length=100,
                allowed_missing_percentage=50,
            )

    def test_simple_beta_target(self):
        beta = SimpleBeta(
            target=self.my_asset,
            regression_length=50,
            allowed_missing_percentage=0.5,
        )
        assert beta.target == self.my_asset

    def test_simple_beta_repr(self):
        beta = SimpleBeta(
            target=self.my_asset,
            regression_length=50,
            allowed_missing_percentage=0.5,
        )
        result = repr(beta)
        expected = f"SimpleBeta({self.my_asset}, length=50, allowed_missing=25)"
        assert result == expected

    def test_simple_beta_graph_repr(self):
        beta = SimpleBeta(
            target=self.my_asset,
            regression_length=50,
            allowed_missing_percentage=0.5,
        )
        result = beta.graph_repr()
        expected = "SimpleBeta('A', 50, 25)"
        assert result == expected


class StatisticalMethodsTestCase(zf.WithSeededRandomPipelineEngine, zf.ZiplineTestCase):
    sids = ASSET_FINDER_EQUITY_SIDS = pd.Index([1, 2, 3], dtype="int64")
    START_DATE = pd.Timestamp("2015-01-31")
    END_DATE = pd.Timestamp("2015-03-01")
    ASSET_FINDER_COUNTRY_CODE = "US"
    SEEDED_RANDOM_PIPELINE_DEFAULT_DOMAIN = US_EQUITIES

    @classmethod
    def make_seeded_random_loader_columns(cls):
        return (*super().make_seeded_random_loader_columns(), EquityPricing.close)

    @classmethod
    def init_class_fixtures(cls):
        super(StatisticalMethodsTestCase, cls).init_class_fixtures()

        # Using these start and end dates because they are a contigous span of
        # 5 days (Monday - Friday) and they allow for plenty of days to look
        # back on when computing correlations and regressions.
        cls.dates = dates = cls.trading_days
        cls.start_date_index = start_date_index = 14
        cls.end_date_index = end_date_index = 18
        cls.pipeline_start_date = cls.trading_days[start_date_index]
        cls.pipeline_end_date = cls.trading_days[end_date_index]

        sids = cls.sids
        cls.assets = assets = cls.asset_finder.retrieve_all(sids)
        cls.my_asset_column = my_asset_column = 0
        cls.my_asset = assets[my_asset_column]
        cls.num_days = num_days = end_date_index - start_date_index + 1
        cls.num_assets = num_assets = len(assets)

        cls.cascading_mask = AssetIDPlusDay() < (sids[-1] + dates[start_date_index].day)
        cls.expected_cascading_mask_result = make_cascading_boolean_array(
            shape=(num_days, num_assets),
        )
        cls.alternating_mask = (AssetIDPlusDay() % 2).eq(0)
        cls.expected_alternating_mask_result = make_alternating_boolean_array(
            shape=(num_days, num_assets),
        )
        cls.expected_no_mask_result = np.full(
            shape=(num_days, num_assets),
            fill_value=True,
            dtype=bool_dtype,
        )

        # Random input for factors.
        cls.col = TestingDataSet.float_col

    @parameter_space(returns_length=[2, 3], correlation_length=[3, 4])
    def test_factor_correlation_methods(self, returns_length, correlation_length):
        """Ensure that `Factor.pearsonr` and `Factor.spearmanr` are consistent
        with the built-in factors `RollingPearsonOfReturns` and
        `RollingSpearmanOfReturns`.
        """
        my_asset = self.my_asset
        start_date = self.pipeline_start_date
        end_date = self.pipeline_end_date
        run_pipeline = self.run_pipeline

        returns = Returns(window_length=returns_length)
        returns_slice = returns[my_asset]

        pearson = returns.pearsonr(
            target=returns_slice,
            correlation_length=correlation_length,
        )
        spearman = returns.spearmanr(
            target=returns_slice,
            correlation_length=correlation_length,
        )
        expected_pearson = RollingPearsonOfReturns(
            target=my_asset,
            returns_length=returns_length,
            correlation_length=correlation_length,
        )
        expected_spearman = RollingSpearmanOfReturns(
            target=my_asset,
            returns_length=returns_length,
            correlation_length=correlation_length,
        )

        columns = {
            "pearson": pearson,
            "spearman": spearman,
            "expected_pearson": expected_pearson,
            "expected_spearman": expected_spearman,
        }

        results = run_pipeline(Pipeline(columns=columns), start_date, end_date)
        pearson_results = results["pearson"].unstack()
        spearman_results = results["spearman"].unstack()
        expected_pearson_results = results["expected_pearson"].unstack()
        expected_spearman_results = results["expected_spearman"].unstack()

        assert_frame_equal(pearson_results, expected_pearson_results)
        assert_frame_equal(spearman_results, expected_spearman_results)

    def test_correlation_methods_bad_type(self):
        """
        Make sure we cannot call the Factor correlation methods on factors or
        slices that are not of float or int dtype.
        """
        # These are arbitrary for the purpose of this test.
        returns_length = 2
        correlation_length = 10

        returns = Returns(window_length=returns_length, inputs=[self.col])
        returns_slice = returns[self.my_asset]

        class BadTypeFactor(CustomFactor):
            inputs = []
            window_length = 1
            dtype = datetime64ns_dtype
            window_safe = True

            def compute(self, today, assets, out):
                pass

        bad_type_factor = BadTypeFactor()
        bad_type_factor_slice = bad_type_factor[self.my_asset]

        with pytest.raises(TypeError):
            bad_type_factor.pearsonr(
                target=returns_slice,
                correlation_length=correlation_length,
            )
        with pytest.raises(TypeError):
            bad_type_factor.spearmanr(
                target=returns_slice,
                correlation_length=correlation_length,
            )
        with pytest.raises(TypeError):
            returns.pearsonr(
                target=bad_type_factor_slice,
                correlation_length=correlation_length,
            )
        with pytest.raises(TypeError):
            returns.spearmanr(
                target=bad_type_factor_slice,
                correlation_length=correlation_length,
            )

    @parameter_space(returns_length=[2, 3], regression_length=[3, 4])
    def test_factor_regression_method(self, returns_length, regression_length):
        """Ensure that `Factor.linear_regression` is consistent with the built-in
        factor `RollingLinearRegressionOfReturns`.
        """
        my_asset = self.my_asset
        start_date = self.pipeline_start_date
        end_date = self.pipeline_end_date
        run_pipeline = self.run_pipeline

        returns = Returns(window_length=returns_length)
        returns_slice = returns[my_asset]

        regression = returns.linear_regression(
            target=returns_slice,
            regression_length=regression_length,
        )
        expected_regression = RollingLinearRegressionOfReturns(
            target=my_asset,
            returns_length=returns_length,
            regression_length=regression_length,
        )

        columns = {
            "regression": regression,
            "expected_regression": expected_regression,
        }

        results = run_pipeline(Pipeline(columns=columns), start_date, end_date)
        regression_results = results["regression"].unstack()
        expected_regression_results = results["expected_regression"].unstack()

        assert_frame_equal(regression_results, expected_regression_results)

    def test_regression_method_bad_type(self):
        """Make sure we cannot call the Factor linear regression method on factors
        or slices that are not of float or int dtype.
        """
        # These are arbitrary for the purpose of this test.
        returns_length = 2
        regression_length = 10

        returns = Returns(window_length=returns_length, inputs=[self.col])
        returns_slice = returns[self.my_asset]

        class BadTypeFactor(CustomFactor):
            window_length = 1
            inputs = []
            dtype = datetime64ns_dtype
            window_safe = True

            def compute(self, today, assets, out):
                pass

        bad_type_factor = BadTypeFactor()
        bad_type_factor_slice = bad_type_factor[self.my_asset]

        with pytest.raises(TypeError):
            bad_type_factor.linear_regression(
                target=returns_slice,
                regression_length=regression_length,
            )
        with pytest.raises(TypeError):
            returns.linear_regression(
                target=bad_type_factor_slice,
                regression_length=regression_length,
            )

    @parameter_space(correlation_length=[2, 3, 4])
    def test_factor_correlation_methods_two_factors(self, correlation_length):
        """Tests for `Factor.pearsonr` and `Factor.spearmanr` when passed another
        2D factor instead of a Slice.
        """
        assets = self.assets
        dates = self.dates
        start_date = self.pipeline_start_date
        end_date = self.pipeline_end_date
        start_date_index = self.start_date_index
        end_date_index = self.end_date_index
        num_days = self.num_days
        run_pipeline = self.run_pipeline

        # Ensure that the correlation methods cannot be called with two 2D
        # factors which have different masks.
        returns_masked_1 = Returns(
            window_length=5,
            inputs=[self.col],
            mask=AssetID().eq(1),
        )
        returns_masked_2 = Returns(
            window_length=5,
            inputs=[self.col],
            mask=AssetID().eq(2),
        )
        with pytest.raises(IncompatibleTerms):
            returns_masked_1.pearsonr(
                target=returns_masked_2,
                correlation_length=correlation_length,
            )
        with pytest.raises(IncompatibleTerms):
            returns_masked_1.spearmanr(
                target=returns_masked_2,
                correlation_length=correlation_length,
            )

        returns_5 = Returns(window_length=5, inputs=[self.col])
        returns_10 = Returns(window_length=10, inputs=[self.col])

        pearson_factor = returns_5.pearsonr(
            target=returns_10,
            correlation_length=correlation_length,
        )
        spearman_factor = returns_5.spearmanr(
            target=returns_10,
            correlation_length=correlation_length,
        )

        columns = {
            "pearson_factor": pearson_factor,
            "spearman_factor": spearman_factor,
        }
        pipeline = Pipeline(columns=columns)

        results = run_pipeline(pipeline, start_date, end_date)
        pearson_results = results["pearson_factor"].unstack()
        spearman_results = results["spearman_factor"].unstack()

        # Run a separate pipeline that calculates returns starting
        # (correlation_length - 1) days prior to our start date. This is
        # because we need (correlation_length - 1) extra days of returns to
        # compute our expected correlations.
        columns = {"returns_5": returns_5, "returns_10": returns_10}
        results = run_pipeline(
            Pipeline(columns=columns),
            dates[start_date_index - (correlation_length - 1)],
            dates[end_date_index],
        )
        returns_5_results = results["returns_5"].unstack()
        returns_10_results = results["returns_10"].unstack()

        # On each day, calculate the expected correlation coefficients
        # between each asset's 5 and 10 day rolling returns. Each correlation
        # is calculated over `correlation_length` days.
        expected_pearson_results = np.full_like(pearson_results, np.nan)
        expected_spearman_results = np.full_like(spearman_results, np.nan)
        for day in range(num_days):
            todays_returns_5 = returns_5_results.iloc[day : day + correlation_length]
            todays_returns_10 = returns_10_results.iloc[day : day + correlation_length]
            for asset, asset_returns_5 in todays_returns_5.items():
                asset_column = int(asset) - 1
                asset_returns_10 = todays_returns_10[asset]
                expected_pearson_results[day, asset_column] = pearsonr(
                    asset_returns_5,
                    asset_returns_10,
                )[0]
                expected_spearman_results[day, asset_column] = spearmanr(
                    asset_returns_5,
                    asset_returns_10,
                )[0]

        expected_pearson_results = pd.DataFrame(
            data=expected_pearson_results,
            index=dates[start_date_index : end_date_index + 1],
            columns=assets,
        )
        assert_frame_equal(pearson_results, expected_pearson_results)

        expected_spearman_results = pd.DataFrame(
            data=expected_spearman_results,
            index=dates[start_date_index : end_date_index + 1],
            columns=assets,
        )
        assert_frame_equal(spearman_results, expected_spearman_results)

    @parameter_space(regression_length=[2, 3, 4])
    def test_factor_regression_method_two_factors(self, regression_length):
        """Tests for `Factor.linear_regression` when passed another 2D factor
        instead of a Slice.
        """
        assets = self.assets
        dates = self.dates
        start_date = self.pipeline_start_date
        end_date = self.pipeline_end_date
        start_date_index = self.start_date_index
        end_date_index = self.end_date_index
        num_days = self.num_days
        run_pipeline = self.run_pipeline

        # The order of these is meant to align with the output of `linregress`.
        outputs = ["beta", "alpha", "r_value", "p_value", "stderr"]

        # Ensure that the `linear_regression` method cannot be called with two
        # 2D factors which have different masks.
        returns_masked_1 = Returns(
            window_length=5,
            inputs=[self.col],
            mask=AssetID().eq(1),
        )
        returns_masked_2 = Returns(
            window_length=5,
            inputs=[self.col],
            mask=AssetID().eq(2),
        )
        with pytest.raises(IncompatibleTerms):
            returns_masked_1.linear_regression(
                target=returns_masked_2,
                regression_length=regression_length,
            )

        returns_5 = Returns(window_length=5, inputs=[self.col])
        returns_10 = Returns(window_length=10, inputs=[self.col])

        regression_factor = returns_5.linear_regression(
            target=returns_10,
            regression_length=regression_length,
        )

        columns = {output: getattr(regression_factor, output) for output in outputs}
        pipeline = Pipeline(columns=columns)

        results = run_pipeline(pipeline, start_date, end_date)

        output_results = {}
        expected_output_results = {}
        for output in outputs:
            output_results[output] = results[output].unstack()
            expected_output_results[output] = np.full_like(
                output_results[output],
                np.nan,
            )

        # Run a separate pipeline that calculates returns starting
        # (regression_length - 1) days prior to our start date. This is because
        # we need (regression_length - 1) extra days of returns to compute our
        # expected regressions.
        columns = {"returns_5": returns_5, "returns_10": returns_10}
        results = run_pipeline(
            Pipeline(columns=columns),
            dates[start_date_index - (regression_length - 1)],
            dates[end_date_index],
        )
        returns_5_results = results["returns_5"].unstack()
        returns_10_results = results["returns_10"].unstack()

        # On each day, for each asset, calculate the expected regression
        # results of Y ~ X where Y is the asset's rolling 5 day returns and X
        # is the asset's rolling 10 day returns. Each regression is calculated
        # over `regression_length` days of data.
        for day in range(num_days):
            todays_returns_5 = returns_5_results.iloc[day : day + regression_length]
            todays_returns_10 = returns_10_results.iloc[day : day + regression_length]
            for asset, asset_returns_5 in todays_returns_5.items():
                asset_column = int(asset) - 1
                asset_returns_10 = todays_returns_10[asset]
                expected_regression_results = linregress(
                    asset_returns_10,
                    asset_returns_5,
                )
                for i, output in enumerate(outputs):
                    expected_output_results[output][day, asset_column] = (
                        expected_regression_results[i]
                    )

        for output in outputs:
            output_result = output_results[output]
            expected_output_result = pd.DataFrame(
                expected_output_results[output],
                index=dates[start_date_index : end_date_index + 1],
                columns=assets,
            )
            assert_frame_equal(output_result, expected_output_result)


class TestVectorizedBeta:
    def compare_with_empyrical(self, dependents, independent):
        INFINITY = 1000000  # close enough
        result = vectorized_beta(
            dependents,
            independent,
            allowed_missing=INFINITY,
        )
        expected = np.array(
            [
                empyrical_beta(dependents[:, i].ravel(), independent.ravel())
                for i in range(dependents.shape[1])
            ]
        )
        assert_equal(result, expected, array_decimal=7)
        return result

    @pytest.mark.parametrize("seed", [1, 2, 3])
    def test_matches_empyrical_beta_aligned(self, seed):
        rand = np.random.RandomState(seed)

        true_betas = np.array([-0.5, 0.0, 0.5, 1.0, 1.5])
        independent = as_column(np.linspace(-5.0, 5.0, 30))
        noise = as_column(rand.uniform(-0.1, 0.1, 30))
        dependents = 1.0 + true_betas * independent + noise

        result = self.compare_with_empyrical(dependents, independent)
        assert (np.abs(result - true_betas) < 0.01).all()

    @pytest.mark.parametrize("seed", [1, 2])
    @pytest.mark.parametrize("pct_dependent", [0.3])
    @pytest.mark.parametrize("pct_independent", [0.75])
    def test_nan_handling_matches_empyrical(self, seed, pct_dependent, pct_independent):
        rand = np.random.RandomState(seed)

        true_betas = np.array([-0.5, 0.0, 0.5, 1.0, 1.5]) * 10
        independent = as_column(np.linspace(-5.0, 10.0, 50))
        noise = as_column(rand.uniform(-0.1, 0.1, 50))
        dependents = 1.0 + true_betas * independent + noise

        # Fill 20% of the input arrays with nans randomly.
        dependents[rand.uniform(0, 1, dependents.shape) < pct_dependent] = np.nan
        independent[independent > np.nanmean(independent)] = np.nan

        # Sanity check that we actually inserted some nans.
        # self.assertTrue(np.count_nonzero(np.isnan(dependents)) > 0)
        assert np.count_nonzero(np.isnan(independent)) > 0

        result = self.compare_with_empyrical(dependents, independent)

        # compare_with_empyrical uses requred_observations=0, so we shouldn't
        # have any nans in the output even though we had some in the input.
        assert not np.isnan(result).any()

    @pytest.mark.parametrize("nan_offset", [-1, 0, 1])
    def test_produce_nans_when_too_much_missing_data(self, nan_offset):
        rand = np.random.RandomState(42)

        true_betas = np.array([-0.5, 0.0, 0.5, 1.0, 1.5])
        independent = as_column(np.linspace(-5.0, 5.0, 30))
        noise = as_column(rand.uniform(-0.1, 0.1, 30))
        dependents = 1.0 + true_betas * independent + noise

        # Write nans in a triangular pattern into the middle of the dependent
        # array.
        nan_grid = np.array(
            [
                [1, 0, 0, 0, 0],
                [1, 1, 0, 0, 0],
                [1, 1, 1, 0, 0],
                [1, 1, 1, 1, 0],
                [1, 1, 1, 1, 1],
            ],
            dtype=bool,
        )
        num_nans = nan_grid.sum(axis=0)
        # Move the grid around in the parameterized tests. The positions
        # shouldn't matter.
        dependents[10 + nan_offset : 15 + nan_offset][nan_grid] = np.nan

        for allowed_missing in range(7):
            results = vectorized_beta(dependents, independent, allowed_missing)
            for i, _ in enumerate(true_betas):
                result = results[i]
                expect_nan = num_nans[i] > allowed_missing
                true_beta = true_betas[i]
                if expect_nan:
                    assert np.isnan(result)
                else:
                    assert np.abs(result - true_beta) < 0.01

    def test_allowed_missing_doesnt_double_count(self):
        # Test that allowed_missing only counts a row as missing one
        # observation if it's missing in both the dependent and independent
        # variable.
        rand = np.random.RandomState(42)
        true_betas = np.array([-0.5, 0.0, 0.5, 1.0, 1.5])
        independent = as_column(np.linspace(-5.0, 5.0, 30))
        noise = as_column(rand.uniform(-0.1, 0.1, 30))
        dependents = 1.0 + true_betas * independent + noise

        # Each column has three nans in the grid.
        dependent_nan_grid = np.array(
            [
                [0, 1, 1, 1, 0],
                [0, 0, 1, 1, 1],
                [1, 0, 0, 1, 1],
                [1, 1, 0, 0, 1],
                [1, 1, 1, 0, 0],
            ],
            dtype=bool,
        )
        # There are also two nans in the independent data.
        independent_nan_grid = np.array([[0], [0], [1], [1], [0]], dtype=bool)

        dependents[10:15][dependent_nan_grid] = np.nan
        independent[10:15][independent_nan_grid] = np.nan

        # With only two allowed missing values, everything should come up nan,
        # because column has at least 3 nans in the dependent data.
        result2 = vectorized_beta(dependents, independent, allowed_missing=2)
        assert_equal(np.isnan(result2), np.array([True, True, True, True, True]))

        # With three allowed missing values, the first and last columns should
        # produce a value, because they have nans at the same rows where the
        # independent data has nans.
        result3 = vectorized_beta(dependents, independent, allowed_missing=3)
        assert_equal(np.isnan(result3), np.array([False, True, True, True, False]))

        # With four allowed missing values, everything but the middle column
        # should produce a value. The middle column will have 5 nans because
        # the dependent nans have no overlap with the independent nans.
        result4 = vectorized_beta(dependents, independent, allowed_missing=4)
        assert_equal(np.isnan(result4), np.array([False, False, True, False, False]))

        # With five allowed missing values, everything should produce a value.
        result5 = vectorized_beta(dependents, independent, allowed_missing=5)
        assert_equal(np.isnan(result5), np.array([False, False, False, False, False]))


class TestVectorizedCorrelation:
    def naive_columnwise_func(self, func, left, right):
        out = np.empty_like(left[0])
        assert left.shape == right.shape

        for col in range(left.shape[1]):
            left_col = left[:, col]
            right_col = right[:, col]
            missing = np.isnan(left_col) | np.isnan(right_col)
            left_col = left_col[~missing]
            right_col = right_col[~missing]
            r, pvalue = func(left_col, right_col)
            out[col] = r

        return out

    def naive_columnwise_pearson(self, left, right):
        return self.naive_columnwise_func(pearsonr, left, right)

    def naive_columnwise_spearman(self, left, right):
        return self.naive_columnwise_func(spearmanr, left, right)

    @pytest.mark.parametrize("seed", [1, 2, 42])
    @pytest.mark.parametrize("nan_offset", [-1, 0, 1])
    @pytest.mark.parametrize("nans", ["dependent", "independent", "both"])
    def test_produce_nans_when_too_much_missing_data(self, seed, nans, nan_offset):
        rand = np.random.RandomState(seed)

        betas = np.array([-0.5, 0.0, 0.5, 1.0, 1.5])
        independents = as_column(np.linspace(-5.0, 5.0, 30)) + np.arange(5)
        noise = as_column(rand.uniform(-2, 2, 30))
        dependents = 1.0 + betas * independents + noise

        # Write nans in a triangular pattern into the middle of the dependent
        # array.
        nan_grid = np.array(
            [
                [1, 1, 1, 1, 1],
                [0, 1, 1, 1, 1],
                [0, 0, 1, 1, 1],
                [0, 0, 0, 1, 1],
                [0, 0, 0, 0, 1],
            ],
            dtype=bool,
        )

        if nans == "dependent" or nans == "both":
            dependents[10 + nan_offset : 15 + nan_offset][nan_grid] = np.nan
        if nans == "independent" or nans == "both":
            independents[10 + nan_offset : 15 + nan_offset][nan_grid] = np.nan

        expected = self.naive_columnwise_pearson(dependents, independents)
        for allowed_missing in list(range(7)) + [10000]:
            results = vectorized_pearson_r(dependents, independents, allowed_missing)
            for i, result in enumerate(results):
                # column i has i + 1 missing values.
                if i + 1 > allowed_missing:
                    assert np.isnan(result)
                else:
                    assert_equal(result, expected[i])

    def test_broadcasting(self):
        _independent = as_column(np.array([1, 2, 3, 4, 5]))
        dependent = _independent * [2.5, 1.0, -3.5]

        def do_check(independent):
            result = vectorized_pearson_r(dependent, independent, allowed_missing=0)
            assert_equal(result, np.array([1.0, 1.0, -1.0]))

        # We should get the same result from passing a N x 1 array or an N x 3
        # array with the column tiled 3 times.
        do_check(_independent)
        do_check(np.tile(_independent, 3))


class TestVectorizedRegressionAndSpearman:
    @staticmethod
    def _run_linregress(dependent, independent):
        class _Out:
            def __init__(self, n):
                self.alpha = np.empty(n, dtype=np.float64)
                self.beta = np.empty(n, dtype=np.float64)
                self.r_value = np.empty(n, dtype=np.float64)
                self.p_value = np.empty(n, dtype=np.float64)
                self.stderr = np.empty(n, dtype=np.float64)

            def __len__(self):
                return len(self.alpha)

        out = _Out(dependent.shape[1])
        RollingLinearRegression.compute(None, None, None, out, dependent, independent)
        return out

    @pytest.mark.parametrize("two_d", [False, True])
    def test_rolling_linear_regression_edge_cases(self, two_d):
        rng = np.random.default_rng(123)
        n, m = 10, 9
        x = np.tile(rng.standard_normal(n)[:, None], (1, m))
        y = rng.standard_normal((n, m))

        # Exact positive and negative linear relationships.
        y[:, 1] = 2.5 * x[:, 1] - 1.25
        y[:, 2] = -3.0 * x[:, 2] + 4.0
        # Constant predictor (degenerate x).
        x[:, 3] = 7.0
        # Constant response (degenerate y).
        y[:, 4] = 4.5
        # Both constant.
        x[:, 5] = 2.0
        y[:, 5] = 5.0
        # Missing value in x and in y.
        x[2, 6] = np.nan
        y[2, 7] = np.nan
        # Large constant offset testing centering stability.
        x[:, 8] = 1e12 + np.arange(n, dtype=np.float64)
        y[:, 8] = 1.5 * x[:, 8] + rng.standard_normal(n)

        out = self._run_linregress(y, x if two_d else x[:, :1])
        for j in range(m):
            xj = x[:, j] if two_d else x[:, 0]
            try:
                ref = linregress(xj, y[:, j])
            except ValueError:
                # SciPy < 1.18 raises ValueError on constant x instead of
                # returning NaNs.
                assert np.isnan(out.alpha[j])
                assert np.isnan(out.beta[j])
                assert np.isnan(out.r_value[j])
                assert np.isnan(out.p_value[j])
                assert np.isnan(out.stderr[j])
                continue
            for field, expected in (
                ("alpha", ref.intercept),
                ("beta", ref.slope),
                ("r_value", ref.rvalue),
                ("p_value", ref.pvalue),
                ("stderr", ref.stderr),
            ):
                got = getattr(out, field)[j]
                if field == "stderr" and (j in (1, 2) or (two_d and j == 8)):
                    # On exact or nearly collinear lines (and large offsets),
                    # residual-variance stderr avoids platform-dependent
                    # (1 - r**2) cancellation in alternative BLAS builds.
                    xc = xj - np.mean(xj)
                    yc = y[:, j] - np.mean(y[:, j])
                    resid = yc - out.beta[j] * xc
                    exact_se = np.sqrt(
                        np.mean(resid * resid) / np.mean(xc * xc) / (n - 2)
                    )
                    np.testing.assert_allclose(got, exact_se, rtol=1e-11, atol=1e-12)
                elif np.isnan(expected):
                    assert np.isnan(got), f"two_d={two_d} col={j} {field}: {got}"
                else:
                    np.testing.assert_allclose(got, expected, rtol=1e-11, atol=1e-12)

        # 1D predictor input is coerced to single-column 2D consistently.
        out_1d = self._run_linregress(y, x[:, 0])
        out_2d = self._run_linregress(y, x[:, :1])
        for field in ("alpha", "beta", "r_value", "p_value", "stderr"):
            np.testing.assert_allclose(getattr(out_1d, field), getattr(out_2d, field))

    @pytest.mark.parametrize("two_d", [False, True])
    def test_rolling_linear_regression_window_length_two(self, two_d):
        x = np.array([[1.0, 1.0, 2.0], [3.0, 3.0, 2.0]])
        y = np.array([[3.0, 4.0, 7.0], [7.0, 4.0, 9.0]])
        out = self._run_linregress(y, x if two_d else x[:, :1])

        # Exact line through two points: y = 2x + 1.
        np.testing.assert_allclose(out.alpha[0], 1.0)
        np.testing.assert_allclose(out.beta[0], 2.0)
        np.testing.assert_allclose(out.r_value[0], 1.0)
        ref0 = linregress(x[:, 0], y[:, 0])
        if np.isnan(ref0.pvalue):
            assert np.isnan(out.p_value[0])
        else:
            np.testing.assert_allclose(out.p_value[0], ref0.pvalue)
        if np.isnan(ref0.stderr):
            assert np.isnan(out.stderr[0])
        else:
            assert out.stderr[0] == 0.0

        # Constant y with non-constant x.
        np.testing.assert_allclose(out.alpha[1], 4.0)
        np.testing.assert_allclose(out.beta[1], 0.0)
        assert np.isnan(out.r_value[1])
        ref1 = linregress(x[:, 1], y[:, 1])
        if np.isnan(ref1.pvalue):
            assert np.isnan(out.p_value[1])
        else:
            np.testing.assert_allclose(out.p_value[1], ref1.pvalue)
        if np.isnan(ref1.stderr):
            assert np.isnan(out.stderr[1])
        else:
            assert out.stderr[1] == 0.0

        # Constant x -> all NaN (in 2D mode, col 2 has constant x = 2.0).
        if two_d:
            assert np.isnan(out.alpha[2])
            assert np.isnan(out.beta[2])
            assert np.isnan(out.r_value[2])
            assert np.isnan(out.p_value[2])
            assert np.isnan(out.stderr[2])

    def test_rolling_linear_regression_int64_inputs(self):
        x = np.arange(1, 11, dtype=np.int64)[:, None]
        y = np.column_stack(
            [
                np.arange(2, 21, 2, dtype=np.int64),
                np.arange(1, 11, dtype=np.int64) ** 2,
            ]
        )
        out = self._run_linregress(y, x)
        for j in range(2):
            ref = linregress(x[:, 0], y[:, j])
            np.testing.assert_allclose(out.alpha[j], ref.intercept, rtol=1e-12)
            np.testing.assert_allclose(out.beta[j], ref.slope, rtol=1e-12)
            np.testing.assert_allclose(out.r_value[j], ref.rvalue, rtol=1e-12)
            np.testing.assert_allclose(out.p_value[j], ref.pvalue, rtol=1e-12)
            np.testing.assert_allclose(out.stderr[j], ref.stderr, rtol=1e-12)

    @pytest.mark.parametrize("two_d", [False, True])
    def test_rolling_spearman_edge_cases(self, two_d):
        rng = np.random.default_rng(321)
        n, m = 12, 7
        x = np.tile(rng.standard_normal(n)[:, None], (1, m))
        y = rng.standard_normal((n, m))

        # Monotone positive, monotone negative, ties, constant, NaN in x, NaN in y.
        y[:, 1] = np.arange(n, dtype=np.float64)
        y[:, 2] = -np.arange(n, dtype=np.float64)
        y[:, 3] = np.array([1.0, 1.0, 2.0, 2.0, 3.0, 3.0, 4.0, 4.0, 5.0, 5.0, 6.0, 6.0])
        y[:, 4] = 3.0
        x[0, 5] = np.nan
        y[0, 6] = np.nan

        out = np.empty(m, dtype=np.float64)
        RollingSpearman.compute(None, None, None, out, y, x if two_d else x[:, :1])
        for j in range(m):
            tj = x[:, j] if two_d else x[:, 0]
            expected = spearmanr(y[:, j], tj)[0]
            if np.isnan(expected):
                assert np.isnan(out[j])
            else:
                np.testing.assert_allclose(out[j], expected, rtol=1e-12, atol=1e-12)

        # Single-observation window always yields NaN.
        out1 = np.empty(3, dtype=np.float64)
        RollingSpearman.compute(
            None,
            None,
            None,
            out1,
            np.array([[1.0, 2.0, 3.0]]),
            np.array([[4.0]]),
        )
        assert np.isnan(out1).all()
