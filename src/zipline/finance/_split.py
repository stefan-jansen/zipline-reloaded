"""Share counts for stock splits, before cash-in-lieu settlement."""

from math import ulp


def split_shares(amount, ratio):
    """Correct one step of division roundoff near a whole share."""
    ratio = float(ratio)
    shares = amount / ratio
    nearest = round(shares)
    # A real fraction can also be one ULP away (for example, a half share
    # at large sizes). Require the stored float to match the integral ratio.
    if (
        nearest
        and 0 < abs(shares - nearest) <= ulp(shares)
        and amount / nearest == ratio
    ):
        return float(nearest)
    return shares
