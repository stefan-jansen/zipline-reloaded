"""Share counts for stock splits, before cash-in-lieu settlement."""

from math import ulp


def split_shares(amount, ratio):
    """Correct one step of division roundoff near a whole share."""
    shares = amount / float(ratio)
    nearest = round(shares)
    if abs(shares - nearest) <= ulp(shares):
        return float(nearest)
    return shares
