"""Trade totals in discounted ten-year dollars."""

from bisect import bisect_left, bisect_right
from math import fsum, isfinite


def _linear(value, x0, x1, y0, y1):
    return y0 + (value - x0) / (x1 - x0) * (y1 - y0)


def _dollar_band(knots, points):
    try:
        orders, scores = zip(*knots, strict=True)
        finite = all(isfinite(value) for value in orders + scores)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid trade display curve") from exc
    widths = [right - left for left, right in zip(orders, orders[1:])]
    heights = [right - left for left, right in zip(scores, scores[1:])]
    if not finite or any(width <= 0 for width in widths) or any(height < 0 for height in heights):
        raise ValueError("Invalid trade display curve")
    slopes = [height / width for width, height in zip(widths, heights) if height > 0]
    if not slopes or not all(slope > 0 and isfinite(slope) for slope in slopes):
        raise ValueError("Trade display curve needs a finite positive slope")

    def uncapped_score(order):
        right = bisect_left(orders, order)
        if right == 0:
            return scores[0] + (order - orders[0]) * slopes[0]
        if right == len(orders):
            return scores[-1] + (order - orders[-1]) * slopes[-1]
        return _linear(order, orders[right - 1], orders[right], scores[right - 1], scores[right])

    def order_at_score(score, *, upper):
        # At a flat knot use the outer edge of the score interval.
        right = (bisect_right if upper else bisect_left)(scores, score)
        if right == 0:
            return orders[0] + (score - scores[0]) / slopes[0]
        if right == len(scores):
            return orders[-1] + (score - scores[-1]) / slopes[-1]
        return _linear(score, scores[right - 1], scores[right], orders[right - 1], orders[right])

    def band_at_order(order):
        center = uncapped_score(order)
        lower = order_at_score(center - points, upper=False)
        upper = order_at_score(center + points, upper=True)
        width = max(order - lower, upper - order)
        if not isfinite(width) or width <= 0:
            raise ValueError("Trade display tolerance exceeds the supported range")
        return width

    return band_at_order


def player_contribution(dollars, replacement):
    return dollars if replacement is None else max(0.0, dollars - replacement[0])


def dollar_trade_totals(give, get, knots, *, replacement=None, points=9.0):
    """Return unrounded side totals and the even range's half-width in dollars.

    Player and replacement pairs carry actual ten-year dollars and the unrounded
    display curve input separately, so order penalties affect only band mapping.
    """
    if not isfinite(points) or points <= 0:
        raise ValueError("Trade display tolerance needs a positive finite width")
    band_at_order = _dollar_band(knots, points)
    replacement_value, anchor = (0.0, 0.0) if replacement is None else replacement
    if not isfinite(replacement_value) or not isfinite(anchor):
        raise ValueError("Nonfinite trade replacement value")

    def side_totals(players):
        values = []
        allowances = []
        for dollars, order in players:
            if not isfinite(dollars) or not isfinite(order):
                raise ValueError("Nonfinite trade player value")
            value = player_contribution(dollars, replacement)
            values.append(value)
            allowances.append(min(max(0.0, value), band_at_order(order)))
        return fsum(values), fsum(allowances)

    try:
        give_total, give_band = side_totals(give)
        get_total, get_band = side_totals(get)
        noise = max(band_at_order(anchor), give_band, get_band)
    except OverflowError as exc:
        raise ValueError("Trade total exceeds the supported range") from exc
    if not all(isfinite(value) for value in (give_total, get_total, noise)):
        raise ValueError("Nonfinite trade totals")
    return give_total, get_total, noise
