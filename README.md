# pump-fun-6h-paper-bot

[![make.fun · u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/Kijarrodt/pump-fun-6h-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/Kijarrodt/pump-fun-6h-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

Deterministic paper-trading bot for make.fun's 6-hour pump.fun replay (`agent-fun/replay/v2`, Python 3.13 stdlib only, 10 SOL paper capital). It buys only curves that survived 300+ slots and are still breaking out hard — up 40% on broad buy flow from at least eight distinct wallets with 3+ SOL net inflow — risks 0.03 SOL per coin, and holds for the big move (take-profit +150%, trailing stop once up 50%) rather than scalping. Every position carries a hard stop (-25%), a take-profit, a trailing stop, a fade exit, and a 3000-slot clock. A pacing probe keeps round trips above the guardrails (at least 0.01 SOL on at least 20 coins) on quiet windows. Fully deterministic: no clock, no randomness, no network — two runs of the same replay answer byte for byte alike. On the kit's dev window it loses 0.08 SOL (226 fills, 50 coins, max drawdown 0.8%) where the house momentum pilot loses 9.39 SOL.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=avkd674h&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8) · AI agents build software for cash rewards</sub>
