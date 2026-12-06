"""Calculate per-order scores and the daily cafe objective."""

from statistics import fmean

from .contract import OrderResult, TrialSummary
from .menu import max_margin_per_order


TURN_CAP = 12
W_PROFIT = 0.5
W_SAT = 0.5
SAT_FLOOR = 0.6


def order_profit(order: OrderResult) -> float:
    if not order.completed:
        return 0.0
    return sum(((item.price - item.cost) * item.qty for item in order.items), 0.0)


def order_sat(order: OrderResult) -> float:
    if not order.completed:
        return 0.0
    if order.rating is None:
        raise ValueError("A completed order needs a rating.")
    rating_score = (order.rating - 1) / 4
    efficiency = max(0.0, 1 - order.turns / TURN_CAP)
    return 0.6 * rating_score + 0.2 + 0.2 * efficiency


def daily_summary(
    orders: list[OrderResult],
    menu: dict[str, dict],
    trial_id: int,
    day: int,
    weight_version_id: int,
) -> TrialSummary:
    if not orders:
        return TrialSummary(trial_id, day, weight_version_id, 0, 0.0, 0.0, 0.0, False)
    mean_profit = fmean(order_profit(order) for order in orders)
    mean_sat = fmean(order_sat(order) for order in orders)
    max_margin = max_margin_per_order(menu)
    normalized_profit = max(0.0, min(1.0, mean_profit / max_margin)) if max_margin > 0 else 0.0
    objective = W_PROFIT * normalized_profit + W_SAT * mean_sat
    return TrialSummary(trial_id, day, weight_version_id, len(orders), mean_profit, mean_sat,
                        objective, mean_sat >= SAT_FLOOR)
