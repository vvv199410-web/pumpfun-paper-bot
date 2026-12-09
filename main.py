"""Pump.fun 6H Paper Bot Sprint: a momentum bot with disciplined exits.

Strategy, in one paragraph: pump.fun coins mostly die, so the bot never
buys a coin on sight. It watches every new curve's price (quote/token
virtual reserves) and only buys once a coin proves real momentum — the
price up at least 35% across its recent samples with at least 10 trades
behind it and real SOL in the curve. Every position is then managed,
never admired: sell everything at +90% (take profit), at -28% (stop
loss), or when the price falls 30% from its peak after having run at
least +50% (trailing stop). One buy per coin, small fixed stakes, and
the position caps from the hello message are always respected, so a bad
hour costs a little and a good coin pays for many bad ones.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL
STAKE_LAMPORTS = SOL // 12  # ~0.083 SOL per position
MIN_BUY_LAMPORTS = SOL // 200
BUY_SLIPPAGE_BPS = 3_000
SELL_SLIPPAGE_BPS = 10_000

MOMENTUM_GAIN = 1.35  # price must be up 35% across the sample window
MOMENTUM_WINDOW = 12  # samples back to compare against
MIN_TRADES = 10
MIN_REAL_QUOTE = 2 * SOL  # at least 2 SOL of real quote reserves
TAKE_PROFIT = 1.90
STOP_LOSS = 0.72
TRAIL_ARM = 1.50  # trailing stop arms once the position is up 50%
TRAIL_DROP = 0.70  # ...and fires when value falls to 70% of its peak

#: mint -> list of recent prices (floats), newest last, capped in length
history = {}
#: mint -> highest value multiple of cost seen since entry
peak_multiple = {}
#: mints the bot has already bought (or tried to): never bought twice
bought = set()
#: mint -> batch seq at which the position was first seen held
first_seen_seq = {}
#: a momentum position that has gone nowhere for this many batches is
#: exited so the slot and the cash can work on a fresher coin
STALE_BATCHES = 600
STALE_MAX_MULTIPLE = 1.10


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def note_price(mint, price):
    h = history.setdefault(mint, [])
    h.append(price)
    if len(h) > 4 * MOMENTUM_WINDOW:
        del h[: len(h) - 2 * MOMENTUM_WINDOW]


def sell_order(mint, holding):
    return {
        "side": "sell",
        "mint": mint,
        "token_amount": holding.token_amount,
        "max_slippage_bps": SELL_SLIPPAGE_BPS,
    }


def manage_positions(state, orders, budget):
    """Apply the exit rules to every open position. Returns orders used."""
    used = 0
    for mint, holding in list(state.positions.items()):
        if used >= budget:
            break
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price is None or holding.cost_lamports <= 0:
            continue
        value = holding.token_amount * price
        multiple = value / holding.cost_lamports
        peak = max(peak_multiple.get(mint, multiple), multiple)
        peak_multiple[mint] = peak
        seen_at = first_seen_seq.setdefault(mint, state.seq)
        stale = (
            state.seq - seen_at > STALE_BATCHES and multiple < STALE_MAX_MULTIPLE
        )
        exit_now = (
            multiple >= TAKE_PROFIT
            or multiple <= STOP_LOSS
            or (peak >= TRAIL_ARM and multiple <= TRAIL_DROP * peak)
            or stale
        )
        if exit_now:
            orders.append(sell_order(mint, holding))
            used += 1
    return used


def hunt_entries(state, orders, budget):
    """Buy coins whose momentum just proved itself. Returns orders used."""
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slots = caps["max_open_positions"] - state.committed_position_count()
    used = 0
    for mint, curve in state.curves.items():
        if used >= budget or slots <= 0:
            break
        if mint in bought or mint in state.positions or curve.complete:
            continue
        price = price_of(curve)
        if price is None:
            continue
        h = history.get(mint, [])
        if len(h) < 3 or curve.trades < MIN_TRADES:
            continue
        if curve.real_quote_reserves < MIN_REAL_QUOTE:
            continue
        base = h[-MOMENTUM_WINDOW] if len(h) >= MOMENTUM_WINDOW else h[0]
        if base <= 0 or price < MOMENTUM_GAIN * base:
            continue
        cap = state.max_buy_lamports(mint)
        if cap < MIN_BUY_LAMPORTS:
            continue
        amount = min(cap, STAKE_LAMPORTS)
        if free < amount + tx:
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            }
        )
        bought.add(mint)
        free -= amount + tx
        slots -= 1
        used += 1
    return used


def on_batch(state, batch):
    # Sample prices for every mint this batch touches.
    touched = set()
    for m in batch.get("marks", []):
        touched.add(m["mint"])
    for e in batch.get("events", []):
        touched.add(e["mint"])
    for mint in touched:
        price = price_of(state.curves.get(mint))
        if price is not None:
            note_price(mint, price)

    caps = state.hello["caps"]
    budget = caps["max_orders_per_batch"]
    orders = []
    used = manage_positions(state, orders, budget)
    hunt_entries(state, orders, budget - used)
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
