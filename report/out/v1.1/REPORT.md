# Kontroll: strategjia v1.1 (config.yaml) — një ekzekutim, pa tuning

Të njëjtat 24 muaj si Phase 1: in-sample 12-01 00:00 → 04-01 00:00 (342 ditë tregtimi), out-of-sample → 12-02 19:40 (175 ditë). Asnjë variant dhe asnjë zgjedhje: vetëm konfigurimi i `config.yaml`.

**Konfigurimi:** `fvg_tf=M15`, `e=-0.1`, `expiry_min=120`, `tp_touch_cancel=False`, `sl_mode=fvg`, `sl_max=1.5`, `exit=A`, `time_filter=all_day`, `bias=none`, `news=exclude`, `first_test_tf=M5`, `bid_levels=True`, `spread=0.15`, `commission=0.07`, `slippage=0.05`

## Rezultati
| variant | trades | trades/day | win % | expectancy R | PF | max DD R | losing streak | % months + | fill % | total R |
|---|---|---|---|---|---|---|---|---|---|---|
| in-sample | 179 | 0.52 | 34.1 | -0.061 | 0.91 | 16.7 | 8 | 37.5 | 40.4 | -10.9 |
| out-of-sample | 90 | 0.51 | 25.6 | -0.271 | 0.64 | 34.7 | 12 | 22.2 | 42.9 | -24.4 |

![equity](equity.png)

Si mbaruan urdhrat:

|  | in-sample | out-of-sample |
|---|---|---|
| SL | 118 | 67 |
| TP | 61 | 23 |
| daily limit | 23 | 4 |
| expired | 92 | 51 |
| fill outside the time filter | 16 | 5 |
| first test missed | 83 | 41 |
| news excluded | 50 | 19 |

## Float (MAE), out-of-sample
|  | p50 | p75 | p90 | max |
|---|---|---|---|---|
| mae_winners_pts | 1.99 | 2.8 | 3.29 | 3.8 |
| mae_losers_pts | 6.17 | 8.08 | 12.08 | 75.23 |
| mae_winners_atr | 0.27 | 0.36 | 0.41 | 0.85 |
| mae_losers_atr | 0.89 | 1.18 | 1.51 | 11.39 |

## BUY / SELL
**in-sample**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| BUY | 69 | 39.1 | 0.067 | 4.7 |
| SELL | 110 | 30.9 | -0.141 | -15.5 |

**out-of-sample**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| BUY | 47 | 25.5 | -0.27 | -12.7 |
| SELL | 43 | 25.6 | -0.273 | -11.8 |

## Sipas dritareve V17 të orës së mbushjes (një trade mund të jetë në disa)
**in-sample**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| Asia session | 89 | 31.5 | -0.145 | -12.9 |
| ICT Asian range | 57 | 40.4 | 0.092 | 5.2 |
| ICT macro 09:33 | 4 | 25.0 | -0.29 | -1.2 |
| ICT macro 11:03 | 2 | 0.0 | -1.0 | -2.0 |
| ICT macro 16:00 | 1 | 0.0 | -1.0 | -1.0 |
| ICT macro 18:00 | 1 | 0.0 | -1.0 | -1.0 |
| ICT macro 22:00 | 1 | 100.0 | 1.695 | 1.7 |
| ICT macro 22:15 | 1 | 100.0 | 1.827 | 1.8 |
| ICT macro 22:40 | 4 | 75.0 | 1.114 | 4.5 |
| ICT macro 22:50 | 1 | 0.0 | -1.0 | -1.0 |
| Last Hour | 7 | 71.4 | 0.997 | 7.0 |
| London KZ | 38 | 39.5 | 0.09 | 3.4 |
| London OR | 8 | 12.5 | -0.684 | -5.5 |
| London Silver Bullet | 13 | 46.2 | 0.286 | 3.7 |
| NY AM Silver Bullet | 2 | 0.0 | -1.0 | -2.0 |
| NY KZ | 12 | 41.7 | 0.191 | 2.3 |
| NY OR | 3 | 0.0 | -1.0 | -3.0 |
| PM OR | 3 | 33.3 | -0.041 | -0.1 |
| PM Silver Bullet | 7 | 42.9 | 0.205 | 1.4 |
| jashtë dritareve V17 | 20 | 20.0 | -0.45 | -9.0 |

**out-of-sample**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| Asia session | 49 | 22.4 | -0.365 | -17.9 |
| ICT Asian range | 40 | 25.0 | -0.294 | -11.8 |
| ICT macro 09:33 | 3 | 33.3 | -0.011 | -0.0 |
| ICT macro 16:00 | 1 | 100.0 | 1.939 | 1.9 |
| ICT macro 18:00 | 1 | 0.0 | -1.0 | -1.0 |
| ICT macro 22:40 | 3 | 0.0 | -1.0 | -3.0 |
| ICT macro 22:50 | 2 | 0.0 | -1.0 | -2.0 |
| Last Hour | 3 | 0.0 | -1.0 | -3.0 |
| London KZ | 12 | 33.3 | -0.046 | -0.6 |
| London OR | 4 | 0.0 | -1.0 | -4.0 |
| NY AM Silver Bullet | 1 | 0.0 | -1.0 | -1.0 |
| NY KZ | 10 | 30.0 | -0.13 | -1.3 |
| NY OR | 2 | 50.0 | 0.423 | 0.8 |
| PM Silver Bullet | 3 | 33.3 | -0.058 | -0.2 |
| jashtë dritareve V17 | 11 | 36.4 | 0.046 | 0.5 |

## Shembujt e referencës
**a)** 2026-12-01 SELL: 11-30 high 3676.84, X 3677.38 at 14:30; M15 bearish FVG 3653.83-3662.21; first retest 16:55

- Nuk u gjet me këtë X. Sweep-et e asaj dite me këtë X dhe si mbaruan:

  - ['London KZ H 3658.65', 'M15 swing high 3658.65', 'M15 swing high 3661.07', 'M15 swing high 3665.72', 'M15 swing high 3666.59', 'M15 swing high 3670.13', 'M15 swing high 3674.41', 'M15 swing high 3676.84'] breach 12-01 13:05, X 3677.38 at 12-01 14:30, CHoCH 12-01 15:15: **no displacement** (12-01 15:35)

**b)** 2026-12-02 BUY: PDL 3587.57, X 3570.77 at 05:15; M15 bullish FVG 3588.30-3594.07; first retest 07:45

- U gjet: pool M15 swing low 3571.64; X 3570.77 at 12-02 05:15; CHoCH 12-02 05:45; zona 3582.30-3586.57 (M15, c1 12-02 05:30); limit (Bid) 3587.66 (SL 3579.43, TP 3604.1) më 12-02 06:15; rezultati: expired.

**c)** 2026-12-02 BUY: NY EQL 3631.39/3631.53, X 3630.48 at 15:12; M15 bullish FVG 3639.91-3645.42; first retest 16:20-16:40

- U gjet: pool EQL 3631.39; X 3630.48 at 12-02 15:10; CHoCH 12-02 15:15; zona 3639.91-3645.42 (M15, c1 12-02 15:00); limit (Bid) 3646.23 (SL 3637.73, TP 3663.23) më 12-02 15:45; rezultati: TP më 12-02 16:23 +1.91R.

## Sweep-et
| si mbaroi | sa |
|---|---|
| no CHoCH | 2592 |
| no displacement | 1643 |
| order | 653 |
| no unfilled FVG | 355 |
| SL too far | 90 |
| price inside the zone | 2 |
