# SPDX-License-Identifier: MIT
"""BTC trading bot for make.fun btc-race-24h-20261201-1800.

Strategy (tuned fresh on this 24h dev window): Donchian breakout + EMA
trend filter for entries, trailing stop + take profit for exits, long
only, one order per reply, 100% of cash per entry.

  - Enter long when the close breaks above the highest close of the
    previous DONCHIAN bars AND fast EMA > slow EMA; buy 100% of cash.
  - Exit everything when the close falls TRAIL below the highest close
    seen since entry, or rises TAKE_PROFIT above the entry close.
  - After an exit fill, wait COOLDOWN bars before re-entering.
  - No orders while warming up (fewer closes than the slow EMA needs).

Tuned parameters (middle of a wide positive plateau on the dev window;
see sweep notes in the repo README): EMA 12/17, Donchian 4,
trailing stop 1.2%, take profit 0.8%, cooldown 2 bars, max slippage 200 bps.
Dev replay: net PnL +$13.46, 17 trades, max drawdown 2.07%.

Deterministic: standard library only, no network, no wall clock, no
randomness. The same bars always produce the same orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# Tuned parameters (see module docstring).
EMA_FAST = 12
EMA_SLOW = 17
DONCHIAN = 4
TRAIL_BPS = 120  # 1.2% below the highest close since entry
TAKE_PROFIT_BPS = 80  # 0.8% above the entry close
COOLDOWN_BARS = 2
MAX_SLIPPAGE_BPS = 200


class Bot:
    def __init__(self):
        self.closes = []  # closes seen, oldest first
        self.ema_fast = None
        self.ema_slow = None
        self.entry_close = 0  # close of the bar the buy was decided on
        self.high_since_entry = 0  # highest close seen while holding
        self.pending_entry_close = None  # entry close of a buy awaiting fill
        self.last_exit_seq = -10 ** 9  # seq of the batch carrying a sell fill

    def on_batch(self, state, batch):
        # Fold in any fills of the previous reply first.
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            if fill.get("side") == "buy" and self.pending_entry_close is not None:
                self.entry_close = self.pending_entry_close
                self.high_since_entry = self.pending_entry_close
                self.pending_entry_close = None
            elif fill.get("side") == "sell":
                self.last_exit_seq = state.seq
                self.entry_close = 0
                self.high_since_entry = 0
        # A rejected buy leaves no pending entry.
        if self.pending_entry_close is not None:
            for fill in batch.get("fills", []):
                if fill.get("side") == "buy" and fill.get("status") == "rejected":
                    self.pending_entry_close = None

        close = state.close(SYMBOL)
        if close is None or state.warming_up:
            return []
        self.closes.append(close)

        alpha_fast = 2.0 / (EMA_FAST + 1)
        alpha_slow = 2.0 / (EMA_SLOW + 1)
        if self.ema_fast is None:
            self.ema_fast = float(close)
            self.ema_slow = float(close)
        else:
            self.ema_fast += alpha_fast * (close - self.ema_fast)
            self.ema_slow += alpha_slow * (close - self.ema_slow)

        # Warm-up must match the offline sweep exactly: first decision only
        # once max(EMA_SLOW, DONCHIAN) + 2 closes are known.
        if len(self.closes) < max(EMA_SLOW, DONCHIAN) + 2:
            return []

        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding is not None else 0
        # Cooldown counts from the batch that carried the sell fill, so a
        # fresh breakout right after an exit has to wait COOLDOWN bars.
        if qty == 0:
            if state.seq - self.last_exit_seq < COOLDOWN_BARS:
                return []
            prev_high = max(self.closes[-DONCHIAN - 1:-1])
            if self.ema_fast > self.ema_slow and close > prev_high and state.cash > 0:
                self.pending_entry_close = close
                return [{
                    "side": "buy",
                    "symbol": SYMBOL,
                    "notional_quote_units": state.cash,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                }]
            return []

        if close > self.high_since_entry:
            self.high_since_entry = close
        trail_hit = close * 10000 < self.high_since_entry * (10000 - TRAIL_BPS)
        tp_hit = close * 10000 >= self.entry_close * (10000 + TAKE_PROFIT_BPS)
        if trail_hit or tp_hit:
            return [{
                "side": "sell",
                "symbol": SYMBOL,
                "qty": qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            }]
        return []


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
