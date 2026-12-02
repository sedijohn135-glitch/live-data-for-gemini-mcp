# Phase 1 — backtest-i i strategjisë v1 (XAUUSD)

Të dhënat: 708,205 qirinj M1 (Bid) nga cTrader Open API, ora MT5. In-sample 12-01 00:00 → 04-01 00:00 (342 ditë tregtimi), out-of-sample → 12-02 19:40 (175 ditë). Kostot: spread 0.15, komision 0.07 pikë/round turn, slippage 0.05 në stop. 1R = hyrja→SL + kostot.

## Kontrolli i qirinjve
M5/M15/H1 të ndërtuar nga M1 kundrejt qirinjve të API-së, kampioni 2026-11-16 → 2026-11-30 (UTC):

| TF | API | të përputhur | OHLC ndryshe | mungojnë në M1 |
|---|---|---|---|---|
| M5 | 2703 | 2703 | 0 | 0 |
| M15 | 901 | 901 | 0 | 0 |
| H1 | 226 | 226 | 0 | 0 |

## Zgjedhja
Pre-declared selection rule: on the in-sample months only, the tested combination with the highest expectancy in R among those with at least 150 trades. Stage 1 = the default and each variant alone; stage 2 = one combination: for every setting, the variant that beat the default's in-sample expectancy (with >= 150 trades), the best one when several did. The pick runs once on the out-of-sample months.

### Të gjitha variantet e testuara — vetëm in-sample
| variant | trades | trades/day | win % | expectancy R | PF | max DD R | losing streak | % months + | fill % | total R |
|---|---|---|---|---|---|---|---|---|---|---|
| default | 115 | 0.34 | 34.8 | 0.001 | 1.0 | 25.0 | 10 | 43.8 | 17.5 | 0.1 |
| FVG M15 | 82 | 0.24 | 34.1 | -0.016 | 0.98 | 14.3 | 13 | 43.8 | 18.3 | -1.3 |
| e -0.10 | 132 | 0.39 | 37.1 | 0.078 | 1.12 | 23.9 | 13 | 62.5 | 19.3 | 10.3 |
| e +0.10 | 94 | 0.27 | 34.0 | -0.023 | 0.97 | 22.0 | 8 | 37.5 | 18.1 | -2.1 |
| e +0.25 | 64 | 0.19 | 29.7 | -0.143 | 0.8 | 21.4 | 10 | 37.5 | 17.4 | -9.1 |
| expiry 60 | 105 | 0.31 | 33.3 | -0.037 | 0.94 | 27.6 | 9 | 37.5 | 16.0 | -3.9 |
| expiry 240 | 119 | 0.35 | 35.3 | 0.014 | 1.02 | 22.5 | 11 | 43.8 | 18.1 | 1.7 |
| TP-touch cancel | 58 | 0.17 | 31.0 | -0.095 | 0.86 | 22.5 | 16 | 31.2 | 8.8 | -5.5 |
| SL beyond X | 51 | 0.15 | 25.5 | -0.254 | 0.66 | 18.1 | 11 | 25.0 | 15.0 | -13.0 |
| SL max 2.0 ATR | 120 | 0.35 | 34.2 | -0.016 | 0.98 | 26.1 | 10 | 43.8 | 17.9 | -1.9 |
| exit B | 115 | 0.34 | 47.0 | -0.123 | 0.77 | 23.9 | 5 | 37.5 | 17.5 | -14.2 |
| exit C | 94 | 0.27 | 20.2 | -0.103 | 0.87 | 25.0 | 15 | 31.2 | 17.0 | -9.7 |
| time KZ+07-09 | 148 | 0.43 | 36.5 | 0.051 | 1.08 | 27.1 | 12 | 62.5 | 22.6 | 7.5 |
| time all day | 283 | 0.83 | 31.8 | -0.084 | 0.88 | 49.7 | 16 | 43.8 | 43.1 | -23.8 |
| bias Judas | 9 | 0.03 | 22.2 | -0.367 | 0.53 | 5.0 | 5 | 6.2 | 22.0 | -3.3 |
| bias DOL | 13 | 0.04 | 23.1 | -0.334 | 0.57 | 8.0 | 8 | 12.5 | 19.1 | -4.3 |
| news excluded | 57 | 0.17 | 40.4 | 0.16 | 1.27 | 12.9 | 9 | 43.8 | 8.7 | 9.1 |
| reference (live config) | 99 | 0.29 | 30.3 | -0.128 | 0.82 | 21.3 | 15 | 31.2 | 22.1 | -12.7 |

**Zgjodhi rregulli:** `time all day`.

## Out-of-sample (një herë)
| variant | trades | trades/day | win % | expectancy R | PF | max DD R | losing streak | % months + | fill % | total R |
|---|---|---|---|---|---|---|---|---|---|---|
| time all day | 133 | 0.76 | 34.6 | 0.01 | 1.01 | 21.6 | 9 | 44.4 | 44.3 | 1.3 |

### Porta për Phase 2
| kushti | vlera | duhet | kaloi |
|---|---|---|---|
| expectancy (R/trade) | 0.01 | >= +0.15 | JO |
| profit factor | 1.01 | >= 1.25 | JO |
| trades | 133 | >= 100 | PO |
| max drawdown (R) | 21.6 | <= 15 | JO |
| positive months % | 44.4 | >= 60 | JO |

**Porta: NUK KALOI.**

![equity](equity.png)
![months](months.png)

## Float (MAE)
Sa shkoi çmimi kundër hyrjes ndërsa trade-i ishte hapur (out-of-sample):

|  | p50 | p75 | p90 | max |
|---|---|---|---|---|
| mae_winners_pts | 1.81 | 2.88 | 4.53 | 16.04 |
| mae_losers_pts | 5.38 | 7.6 | 10.94 | 27.0 |
| mae_winners_atr | 0.3 | 0.43 | 0.62 | 1.07 |
| mae_losers_atr | 0.84 | 1.19 | 1.45 | 1.96 |

![mae](mae.png)

## Ndarjet — in-sample
**window**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| 07-09 | 31 | 45.2 | 0.302 | 9.4 |
| London KZ 09-12 | 32 | 37.5 | 0.073 | 2.3 |
| NY KZ 14-17 | 71 | 32.4 | -0.067 | -4.8 |
| other | 149 | 27.5 | -0.206 | -30.7 |

**direction**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| BUY | 109 | 25.7 | -0.262 | -28.6 |
| SELL | 174 | 35.6 | 0.028 | 4.8 |

**pool**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| Asian | 20 | 35.0 | 0.0 | 0.0 |
| EQH/EQL | 81 | 34.6 | -0.007 | -0.6 |
| London KZ | 17 | 41.2 | 0.185 | 3.1 |
| M15 swing | 137 | 30.7 | -0.114 | -15.6 |
| PDH/PDL | 18 | 27.8 | -0.203 | -3.7 |
| prev NY KZ | 10 | 10.0 | -0.706 | -7.1 |

**day bias**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| BEARISH | 12 | 41.7 | 0.181 | 2.2 |
| BULLISH | 22 | 13.6 | -0.603 | -13.3 |
| UNCLEAR | 249 | 32.9 | -0.051 | -12.7 |

**news-tagged**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| no | 223 | 33.2 | -0.044 | -9.8 |
| yes | 60 | 26.7 | -0.232 | -13.9 |

## Ndarjet — out-of-sample
**window**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| 07-09 | 10 | 20.0 | -0.414 | -4.1 |
| London KZ 09-12 | 11 | 9.1 | -0.735 | -8.1 |
| NY KZ 14-17 | 28 | 32.1 | -0.063 | -1.8 |
| other | 84 | 40.5 | 0.182 | 15.3 |

**direction**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| BUY | 78 | 23.1 | -0.324 | -25.3 |
| SELL | 55 | 50.9 | 0.483 | 26.6 |

**pool**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| Asian | 7 | 14.3 | -0.584 | -4.1 |
| EQH/EQL | 21 | 42.9 | 0.256 | 5.4 |
| London KZ | 16 | 31.2 | -0.085 | -1.4 |
| M15 swing | 74 | 32.4 | -0.057 | -4.2 |
| PDH/PDL | 11 | 54.5 | 0.597 | 6.6 |
| prev NY KZ | 4 | 25.0 | -0.254 | -1.0 |

**day bias**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| BEARISH | 5 | 0.0 | -1.0 | -5.0 |
| BULLISH | 5 | 40.0 | 0.155 | 0.8 |
| UNCLEAR | 123 | 35.8 | 0.045 | 5.5 |

**news-tagged**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| no | 110 | 36.4 | 0.062 | 6.8 |
| yes | 23 | 26.1 | -0.24 | -5.5 |

## Ndjeshmëria ndaj spread-it
| spread | IS expectancy | IS PF | OOS expectancy | OOS PF | OOS trades |
|---|---|---|---|---|---|
| 0.1 | -0.083 | 0.88 | -0.005 | 0.99 | 132 |
| 0.15 | -0.084 | 0.88 | 0.01 | 1.01 | 133 |
| 0.2 | -0.119 | 0.83 | 0.01 | 1.02 | 133 |
| 0.3 | -0.154 | 0.78 | 0.024 | 1.04 | 137 |

## Walk-forward (4 blloqe × 6 muaj)
Blloku 1 nuk ka të dhëna para tij; blloqet 2–4 zgjedhin variantin me të njëjtin rregull mbi gjithë të dhënat para bllokut.

| blloku | `time all day` expectancy | trades | zgjedhja WF | WF expectancy | WF trades |
|---|---|---|---|---|---|
| 12-01 → 06-01 | -0.251 | 103 | — | — | — |
| 06-01 → 12-01 | -0.092 | 107 | time all day | -0.092 | 107 |
| 12-01 → 06-01 | 0.143 | 100 | time all day | 0.143 | 100 |
| 06-01 → 12-01 | -0.009 | 103 | time all day | -0.009 | 103 |

## Shembujt e referencës (FVG M15, SL te skaji i largët, KZ + 07:00–09:00)
**a)** 2026-12-01 SELL: 11-30 high 3676.84, X 3677.38 at 14:30; M15 bearish FVG 3653.83-3662.21; first retest 16:55

- Nuk u gjet me këtë X. Sweep-et e asaj dite me këtë X dhe si mbaruan:

  - ['London KZ H 3658.65', 'M15 swing high 3658.65', 'M15 swing high 3661.07', 'M15 swing high 3665.72', 'M15 swing high 3666.59', 'M15 swing high 3670.13', 'M15 swing high 3674.41', 'M15 swing high 3676.84'] breach 12-01 13:05, X 3677.38 at 12-01 14:30, CHoCH 12-01 15:15: **no displacement** (12-01 15:35)

**b)** 2026-12-02 BUY: PDL 3587.57, X 3570.77 at 05:15; M15 bullish FVG 3588.30-3594.07; first retest 07:45

- U gjet: pool M15 swing low 3571.64; X 3570.77 at 12-02 05:15; CHoCH 12-02 05:45; zona 3582.30-3586.57 (M15, c1 12-02 05:30); limit 3586.57 (SL 3579.43, TP 3600.84) më 12-02 06:15; rezultati: expired.

**c)** 2026-12-02 BUY: NY EQL 3631.39/3631.53, X 3630.48 at 15:12; M15 bullish FVG 3639.91-3645.42; first retest 16:20-16:40

- U gjet: pool EQL 3631.39; X 3630.48 at 12-02 15:10; CHoCH 12-02 15:15; zona 3639.91-3645.42 (M15, c1 12-02 15:00); limit 3645.42 (SL 3637.73, TP 3660.79) më 12-02 15:45; rezultati: first test missed.

## Përfundimi (Phase 1)

**Porta për Phase 2 nuk kaloi.** Me kostot e përfshira, strategjia v1 nuk ka edge të provuar në këto 24 muaj.
Varianti i zgjedhur dha out-of-sample **+0.01R për trade, PF 1.01**, drawdown 21.6R dhe 44% muaj pozitivë. Kaloi vetëm
kushti i numrit të trade-ve. Sipas dosjes, Phase 1 ndalon këtu: nuk e përsëris backtest-in derisa të kalojë.

**Çfarë duhet ditur për zgjedhjen:**
- Rregulli i deklaruar që më parë kërkon ≥ 150 trade in-sample. Me filtrin KZ, strategjia jep vetëm ~0.34 trade në
  ditë (115 trade në 16 muaj), prandaj i vetmi variant që e kaloi pragun ishte "time all day" (283 trade), edhe pse
  in-sample ishte −0.084R.
- Asnjë variant tjetër nuk e mundi default-in me ≥ 150 trade, prandaj faza 2 (kombinimi) mbeti bosh.
- Varianti më i mirë in-sample, "news excluded" (+0.16R, PF 1.27), kishte vetëm 57 trade, ndaj nuk lejohej. Nuk e
  provova out-of-sample: do të ishte tuning mbi out-of-sample.

**Float-i ("0 float"):**
- Fituesit shkuan kundër hyrjes mesatarisht 1.8 pikë (0.30 ATR), dhe 4.5 pikë në 90% të rasteve.
- Humbësit shkuan mesatarisht 5.4 pikë.
- Me këto rregulla, një hyrje pa float nuk është realiste.
- Hyrjet më thellë në zonë humbën më shumë in-sample: e +0.10 → −0.023R, e +0.25 → −0.143R.

**Shembujt e referencës:**
- **a)** Sweep-i u gjet (X 3677.38 në 14:30, CHoCH 15:15), por asnjë qiri M5 bearish me range ≥ 2×ATR10 nuk erdhi nga X
  deri te CHoCH + 3 qirinj. Rregulli i displacement-it e refuzon.
- **b)** Sweep-i u gjet (X 3570.77 në 05:15). Rregulli "FVG-ja e parë e pambushur" zgjodhi FVG-në M15 3582.30–3586.57,
  jo zonën tënde 3588.30–3594.07. Limit-i 3586.57 skadoi pa u prekur, dhe me "një urdhër për sweep" zona jote nuk
  përdoret.
- **c)** U gjet saktë: EQL 3631.39, X 3630.48, zona 3639.91–3645.42, limit 3645.42. Në M1, rregulli "vetëm testi i parë"
  e anuloi në 16:17:
  - në 16:16 Ask-u erdhi 0.97 pikë mbi hyrje, brenda 0.2×ATR = 1.62;
  - në 16:17 u ngrit 4.57 pikë mbi të, ≥ 0.5×ATR = 4.05;
  - kjo ndodhi 3–5 minuta para mbushjes tënde në 16:20–16:22.

  Në M5 i njëjti rregull nuk anulon, sepse të dyja lëvizjet ndodhin brenda një qiriri.

**Tre ndryshime që propozoj** (nga in-sample dhe shembujt, jo nga out-of-sample). Asnjë nuk është testuar; çdo test
i ri kërkon të dhëna të reja out-of-sample ose miratimin tënd:
1. **Përjashto mbushjet ±30 min nga 15:15 / 15:30 / 17:00 (lajmet USD).**
   - Trade-t afër lajmeve dhanë −0.23R in-sample, kundrejt −0.04R të tjerat.
   - "news excluded" ishte i vetmi variant me expectancy ≥ +0.15 dhe PF ≥ 1.25 in-sample, por me pak trade.
2. **Hyrja 0.10×ATR para buzës së zonës (e = −0.10), jo te buza ose më thellë.**
   - In-sample dha +0.078R kundrejt +0.001R: mbushet më shpesh dhe humbet më pak fitues.
   - Sa më thellë hyrja, aq më keq.
3. **Gjyko "testin e parë" me qirinj M5 të mbyllur, jo me M1.**
   - In-sample 172 nga 656 urdhra u anuluan nga ky rregull.
   - Shembulli c) u anulua nga një prekje 1-pikëshe në M1, minuta para hyrjes reale.
   - Kështu e lexon edhe operatori grafikun.

Shënim për ndershmërinë:
- Gjatë Phase 1 gjeta dhe rregullova një gabim: variantet "expiry 60/240" përdornin urdhrat e cache-uar me skadim
  120 min. Pas rregullimit u ekzekutua gjithçka nga e para. Zgjedhja nuk ndryshoi, dhe varianti i zgjedhur nuk
  varet nga skadimi.
- Kufiri in-sample/out-of-sample u rregullua (dhjetori 2024 është muaj i plotë) para se të shihej ndonjë rezultat.


## 20 trade shembull (time all day)
![trade_01.png](trade_01.png)
![trade_02.png](trade_02.png)
![trade_03.png](trade_03.png)
![trade_04.png](trade_04.png)
![trade_05.png](trade_05.png)
![trade_06.png](trade_06.png)
![trade_07.png](trade_07.png)
![trade_08.png](trade_08.png)
![trade_09.png](trade_09.png)
![trade_10.png](trade_10.png)
![trade_11.png](trade_11.png)
![trade_12.png](trade_12.png)
![trade_13.png](trade_13.png)
![trade_14.png](trade_14.png)
![trade_15.png](trade_15.png)
![trade_16.png](trade_16.png)
![trade_17.png](trade_17.png)
![trade_18.png](trade_18.png)
![trade_19.png](trade_19.png)
![trade_20.png](trade_20.png)
