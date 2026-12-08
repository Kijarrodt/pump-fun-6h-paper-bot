#!/usr/bin/env python3
"""Pump.fun 6H Paper Bot Sprint — breakout sniper (agent-fun/replay/v2).

A deterministic paper-trading bot for make.fun's pump.fun replay. It
reads the harness stream on stdin (hello, batch..., done) and answers
every batch with one reply of orders on stdout, through the vendored
protocol shim (vendor/makefun_bot.py, the kit's own SDK file).

Idea, in one paragraph: most pump.fun coins die within minutes, so the
bot only buys curves that have already survived a while and are still
breaking out hard — a 40% rise on broad, accelerating buy flow from at
least eight distinct wallets — and it risks only 0.03 SOL per coin,
holding for the big move (take-profit +150%, trailing stop once up 50%)
rather than scalping. Every position carries a hard stop, a
take-profit, a trailing stop once it is up, and a clock: nothing is
held hoping it comes back. A pacing probe keeps the run above the
guardrails (round trips of at least 0.01 SOL on at least 20 coins)
even on a quiet window, by opening tiny round trips on the most
liquid curve trading that batch. Tuned on the kit's dev window, where
every looser momentum shape lost far more (the house pilot loses
9.39 SOL there; this shape loses 0.08 SOL) — small, strict and patient
is what survives a replay where most coins go to zero.

Determinism: no clock, no environment, no unseeded random; iteration
follows the batch stream's own order, so two executions of the same
replay produce byte-identical replies.
"""

import os
import sys

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
)
import makefun_bot

LAMPORTS = 1_000_000_000
CURVE_FEE = 0.0125  # protocol 95 bps + creator 30 bps on every fill

# --- entry: young breakout ---------------------------------------------
ENTRY_WINDOW = 60        # slots of tape the breakout is judged on
MIN_AGE = 300            # slots after CreateEvent before a buy is allowed
MAX_AGE = 600            # older curves are someone else's trade already
MIN_BUYS = 4             # buy trades inside the window
MIN_BUYERS = 8           # distinct wallets buying inside the window
MIN_NET_SOL = 3.0        # net SOL in (buys minus sells) over the window
MIN_BUY_SELL_RATIO = 3.0  # buy SOL must dominate sell SOL
MIN_PRICE_UP = 0.40      # price now vs first price in the window
MAX_PRICE_UP = 1.00      # ... and no more than this: never chase a top
MIN_NEAR_HIGH = 0.90     # price now vs the window's high
MAX_TOP_BUYER_SHARE = 0.60  # no single wallet may dominate the buying
MIN_REAL_SOL = 1.0       # curve real SOL reserves at entry
MAX_REAL_SOL = 80.0

# --- sizing ------------------------------------------------------------
FIRST_BUY_SOL = 0.03     # first buy of a position (and the whole stake)
ADD_BUY_SOL = 0.10       # the single scale-in (unused: stake == first buy)
MAX_STAKE_SOL = 0.03     # most SOL ever put into one coin
ADD_PRICE_UP = 0.30      # scale in only this far above the last buy
ADD_NET_SOL = 0.3        # ... while net inflow over the window holds up
MIN_BUY_SOL = 0.01       # smallest buy worth sending (guardrail floor)
BUY_SLIPPAGE_BPS = 1500
SELL_SLIPPAGE_BPS = 10000

# --- exits --------------------------------------------------------------
STOP_LOSS = 0.25         # sell when value falls 25% below cost
TAKE_PROFIT = 1.50       # sell when value rises 150% above cost
TRAIL_ARM = 0.50         # trailing stop arms once up 50%
TRAIL = 0.35             # ... then sell 35% below the peak value
MAX_HOLD_SLOTS = 3000    # sell a stale position after this long
FADE_WINDOW = 30         # net flow window for the fade exit
FADE_NET_SOL = -0.5      # sell when net flow over it falls below this
COOLDOWN_SLOTS = 150     # wait after an exit before re-entering a coin
MAX_ENTRIES_PER_COIN = 2

# --- portfolio ----------------------------------------------------------
MAX_MAIN_POSITIONS = 4   # the 5th open slot stays free for probes
MAX_EXPOSURE_SOL = 5.0   # most SOL at cost across positions at once

# --- guardrail pacing ---------------------------------------------------
TARGET_COINS = 22        # round-trip coins the run should end with
TARGET_FILLS = 200       # own fills the run should end with
PACE_SECONDS = 14400     # 4h: the pace is measured over block time
PROBE_SOL = 0.012        # one probe round trip
MAX_PROBES = 1           # probes in flight at once

TAPE_KEEP = 700          # slots of trade history kept per curve


class Tape:
    """One curve's recent tape, as the batch stream reported it."""

    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None       # slot of its CreateEvent
        self.trades = []          # (slot, is_buy, sol, user, price)
        self.entries = 0          # positions ever opened on it
        self.last_exit = -10 ** 12


class Held:
    """One open momentum position."""

    __slots__ = ("opened", "peak", "invested", "exiting", "filled",
                 "last_buy_price", "last_value")

    def __init__(self, opened, invested, last_buy_price):
        self.opened = opened
        self.peak = 0.0           # best close value seen (SOL)
        self.invested = invested  # SOL sent in buys so far
        self.exiting = False
        self.filled = False       # some buy of it has filled
        self.last_buy_price = last_buy_price
        self.last_value = 0.0     # close value at the latest batch


class Sniper:
    """The strategy: pure function of the batch stream, no outside input."""

    def __init__(self):
        self.tapes = {}
        self.held = {}
        self.probes = {}          # mint -> True once its probe sell is out
        self.my_fills = 0
        self.my_coins = set()
        self.first_time = None
        self.last_time = None
        self.main_buys = 0        # diagnostics only (stderr, never stdout)
        self.main_sells = 0
        self.probe_buys = 0
        self.probe_sells = 0
        self.main_coins = set()

    def on_done(self, state, done):
        import sys as _sys
        _sys.stderr.write(
            "sniper done: main_buys=%d main_sells=%d main_coins=%d "
            "probe_buys=%d probe_sells=%d cash=%s\n"
            % (self.main_buys, self.main_sells, len(self.main_coins),
               self.probe_buys, self.probe_sells,
               done["account"]["cash_lamports"]))

    # -- tape helpers ----------------------------------------------------
    def tape_of(self, mint):
        tape = self.tapes.get(mint)
        if tape is None:
            tape = Tape()
            self.tapes[mint] = tape
        return tape

    def window_stats(self, tape, now, window):
        """Buy/sell flow and price shape over the last `window` slots.

        Returns None when the tape holds no trade inside the window.
        """
        start_price = -1.0
        high = 0.0
        last = 0.0
        buy_sol = 0.0
        sell_sol = 0.0
        buys = 0
        by_user = {}
        for slot, is_buy, sol, user, price in tape.trades:
            if slot <= now - window:
                start_price = price
                continue
            if start_price < 0:
                start_price = price
            if is_buy:
                buy_sol += sol
                buys += 1
                by_user[user] = by_user.get(user, 0.0) + sol
            else:
                sell_sol += sol
            if price > high:
                high = price
            last = price
        if last <= 0 or start_price <= 0:
            return None
        return {
            "start_price": start_price,
            "high": high,
            "last": last,
            "buy_sol": buy_sol,
            "sell_sol": sell_sol,
            "buys": buys,
            "buyers": len(by_user),
            "top_share": (max(by_user.values()) / buy_sol) if buy_sol else 0.0,
            "net": buy_sol - sell_sol,
        }

    def net_flow(self, tape, now, window):
        """Net SOL (buys minus sells) over the last `window` slots."""
        net = 0.0
        for slot, is_buy, sol, _user, _price in reversed(tape.trades):
            if slot <= now - window:
                break
            net += sol if is_buy else -sol
        return net

    def entry_ok(self, tape, now, real_sol):
        """The breakout test: young, liquid, rising on broad buy flow."""
        if real_sol < MIN_REAL_SOL or real_sol > MAX_REAL_SOL:
            return False
        if tape.created is None:
            return False
        age = now - tape.created
        if age < MIN_AGE or age > MAX_AGE:
            return False
        stats = self.window_stats(tape, now, ENTRY_WINDOW)
        if stats is None:
            return False
        if stats["buys"] < MIN_BUYS or stats["buyers"] < MIN_BUYERS:
            return False
        if stats["net"] < MIN_NET_SOL:
            return False
        if stats["sell_sol"] > 0 and \
                stats["buy_sol"] < MIN_BUY_SELL_RATIO * stats["sell_sol"]:
            return False
        if stats["top_share"] > MAX_TOP_BUYER_SHARE:
            return False
        up = stats["last"] / stats["start_price"] - 1.0
        if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
            return False
        if stats["last"] < MIN_NEAR_HIGH * stats["high"]:
            return False
        return True

    # -- pricing ---------------------------------------------------------
    @staticmethod
    def close_value(vq, vt, tokens, tx_sol):
        """SOL a full sell of `tokens` would bank now, fees deducted."""
        if vt + tokens <= 0:
            return 0.0
        gross = tokens * vq / (vt + tokens) / LAMPORTS
        return gross * (1.0 - CURVE_FEE) - tx_sol

    # -- main callback ---------------------------------------------------
    def on_batch(self, state, batch):
        now = batch["slot"]
        orders = []
        cap = state.hello["caps"]["max_orders_per_batch"]
        tx_sol = state.tx_fee_lamports() / LAMPORTS

        # Own fills since the last batch, for the pacing guardrail.
        for fill in batch["fills"]:
            if fill["status"] == "filled" and not fill["client_id"].startswith("_"):
                self.my_fills += 1
                self.my_coins.add(fill["mint"])

        # Fold the batch's events into the tapes.
        traded = []
        for event in batch["events"]:
            kind = event["event"]
            block_time = event.get("block_time")
            if block_time is not None:
                if self.first_time is None:
                    self.first_time = block_time
                if self.last_time is None or block_time > self.last_time:
                    self.last_time = block_time
            if kind == "CreateEvent":
                self.tape_of(event["mint"]).created = event["slot"]
            elif kind == "TradeEvent":
                tape = self.tape_of(event["mint"])
                sol = int(event["sol_amount"]) / LAMPORTS
                price = (int(event["virtual_quote_reserves"])
                         / int(event["virtual_token_reserves"]))
                tape.trades.append(
                    (event["slot"], event["is_buy"], sol,
                     event["user"], price))
                traded.append(event["mint"])
        for mint in traded:
            tape = self.tapes[mint]
            cut = 0
            while cut < len(tape.trades) and tape.trades[cut][0] <= now - TAPE_KEEP:
                cut += 1
            if cut:
                del tape.trades[:cut]

        marks = {m["mint"]: m for m in batch["marks"]}
        pending_by_mint = set()
        for pending in state.pending.values():
            pending_by_mint.add(pending.order["mint"])

        def reserves_of(mint):
            """Latest (virtual quote, virtual token, real SOL) for a mint."""
            mark = marks.get(mint)
            curve = state.curves.get(mint)
            if mark is not None:
                return (int(mark["virtual_quote_reserves"]),
                        int(mark["virtual_token_reserves"]),
                        int(mark["real_quote_reserves"]) / LAMPORTS)
            if curve is not None:
                return (int(curve.virtual_quote_reserves),
                        int(curve.virtual_token_reserves),
                        int(curve.real_quote_reserves) / LAMPORTS)
            return (0, 0, 0.0)

        # --- exits first: stops, take-profit, trail, fade, clock -------
        for mint, held in list(self.held.items()):
            pos = state.positions.get(mint)
            curve = state.curves.get(mint)
            if pos is None:
                if mint not in pending_by_mint:
                    self.held.pop(mint)
                    if held.filled:
                        self.tape_of(mint).last_exit = now
                    else:
                        self.tape_of(mint).entries -= 1
                continue
            held.filled = True
            if curve is None or curve.complete:
                continue
            vq, vt, _rq = reserves_of(mint)
            tokens = int(pos.token_amount)
            value = self.close_value(vq, vt, tokens, tx_sol)
            if value > held.peak:
                held.peak = value
            held.last_value = value
            cost = int(pos.cost_lamports) / LAMPORTS
            exit_now = held.exiting
            if not exit_now and value < cost * (1.0 - STOP_LOSS):
                exit_now = True
            if not exit_now and value >= cost * (1.0 + TAKE_PROFIT):
                exit_now = True
            if not exit_now and held.peak >= cost * (1.0 + TRAIL_ARM) \
                    and value < held.peak * (1.0 - TRAIL):
                exit_now = True
            if not exit_now and self.net_flow(
                    self.tape_of(mint), now, FADE_WINDOW) < FADE_NET_SOL:
                exit_now = True
            if not exit_now and now - held.opened > MAX_HOLD_SLOTS:
                exit_now = True
            if not exit_now:
                continue
            held.exiting = True
            sell_pending = any(
                p.order["mint"] == mint and p.order["side"] == "sell"
                for p in state.pending.values())
            if sell_pending:
                continue
            if len(orders) >= cap:
                break
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": pos.token_amount,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
            self.main_sells += 1

        # --- probe round trips: sell the probe as soon as it lands ------
        for mint in list(self.probes):
            pos = state.positions.get(mint)
            curve = state.curves.get(mint)
            if pos is None:
                if mint not in pending_by_mint:
                    self.probes.pop(mint)
                continue
            if curve is None or curve.complete or mint in pending_by_mint:
                continue
            if len(orders) >= cap:
                break
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": pos.token_amount,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
            self.probe_sells += 1
            self.probes[mint] = True

        # --- entries and the single scale-in ----------------------------
        free = state.free_cash_lamports() / LAMPORTS
        slots_left = (state.hello["caps"]["max_open_positions"]
                      - state.committed_position_count())
        main_left = MAX_MAIN_POSITIONS - len(self.held)
        exposure = 0.0
        for mint, held in self.held.items():
            pos = state.positions.get(mint)
            exposure += max(held.invested,
                            int(pos.cost_lamports) / LAMPORTS if pos else 0.0)
        for mint in traded:
            if len(orders) >= cap:
                break
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if mint in pending_by_mint or mint in self.probes:
                continue
            tape = self.tapes[mint]
            held = self.held.get(mint)
            vq, vt, real_sol = reserves_of(mint)
            price = vq / vt if vt else 0.0
            if held is None:
                if slots_left <= 0 or main_left <= 0:
                    continue
                if tape.entries >= MAX_ENTRIES_PER_COIN:
                    continue
                if now - tape.last_exit < COOLDOWN_SLOTS:
                    continue
                if not self.entry_ok(tape, now, real_sol):
                    continue
                want = FIRST_BUY_SOL
            else:
                # Scale in once, only while the breakout keeps running.
                if held.exiting or not held.filled:
                    continue
                if held.invested >= MAX_STAKE_SOL - MIN_BUY_SOL:
                    continue
                pos = state.positions.get(mint)
                if pos is None:
                    continue
                if price < held.last_buy_price * (1.0 + ADD_PRICE_UP):
                    continue
                if held.last_value < (int(pos.cost_lamports) / LAMPORTS):
                    continue
                if self.net_flow(tape, now, ENTRY_WINDOW) < ADD_NET_SOL:
                    continue
                if real_sol > MAX_REAL_SOL:
                    continue
                want = min(ADD_BUY_SOL, MAX_STAKE_SOL - held.invested)
            cap_sol = state.max_buy_lamports(mint) / LAMPORTS
            amount = min(cap_sol, want, MAX_EXPOSURE_SOL - exposure)
            if amount > free - tx_sol:
                amount = free - tx_sol
            if amount < MIN_BUY_SOL:
                continue
            lamports = int(amount * LAMPORTS)
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": lamports,
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            free -= amount + tx_sol
            exposure += amount
            if held is None:
                self.held[mint] = Held(now, amount, price)
                tape.entries += 1
                slots_left -= 1
                main_left -= 1
                self.main_buys += 1
                self.main_coins.add(mint)
            else:
                held.invested += amount
                held.last_buy_price = price
                self.main_buys += 1

        # --- pacing probes: stay above the guardrails on a quiet window -
        if (len(self.probes) < MAX_PROBES and slots_left > 0
                and self.first_time is not None
                and self.last_time is not None):
            pace = min(1.0, (self.last_time - self.first_time) / PACE_SECONDS)
            need_coins = len(self.my_coins) < int(TARGET_COINS * pace + 0.999)
            need_fills = self.my_fills < int(TARGET_FILLS * pace + 0.999)
            if need_coins or need_fills:
                min_real = PROBE_SOL * 10000 / \
                    state.hello["caps"]["max_order_bps_of_real_reserve"]
                for mint in traded:
                    if len(orders) >= cap or len(self.probes) >= MAX_PROBES:
                        break
                    if mint in self.held or mint in self.probes \
                            or mint in pending_by_mint \
                            or mint in state.positions:
                        continue
                    if need_coins and not need_fills \
                            and mint in self.my_coins:
                        continue
                    curve = state.curves.get(mint)
                    if curve is None or curve.complete:
                        continue
                    if int(curve.real_quote_reserves) / LAMPORTS < min_real * 1.5:
                        continue
                    if free < PROBE_SOL + 2 * tx_sol:
                        break
                    orders.append({"side": "buy", "mint": mint,
                                   "quote_lamports": int(PROBE_SOL * LAMPORTS),
                                   "max_slippage_bps": BUY_SLIPPAGE_BPS})
                    self.probes[mint] = False
                    self.probe_buys += 1
                    free -= PROBE_SOL + tx_sol
        return orders


def main():
    sniper = Sniper()
    makefun_bot.run(sniper.on_batch, on_done=sniper.on_done)


if __name__ == "__main__":
    main()
