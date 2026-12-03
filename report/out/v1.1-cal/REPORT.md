# v1.1-cal dhe hipotezat H1a–H4

2,445,458 qirinj M1 XAUUSD (cTrader, Bid). In-sample 2023-01-01 → 12-02 19:40 (1012 ditë tregtimi; pjesa nga 2024-12 ishte parë tashmë). Out-of-sample 2020-01-01 → 2022-12-31 (775 ditë), i paparë deri tani.

## Kalendari i lajmeve (TASK_bot §3.10)
`backtest/usd_high_news_2020-2026.csv`: 1336 lajme USD me impakt të lartë (ForexFactory, ora MT5 = ora e New York-ut + 7). **v1.1-cal** = v1.1 me këtë kalendar: pa mbushje ±30 min nga çdo lajm, si live.

| përjashtimi i lajmeve (in-sample) | mbushje të hequra |
|---|---|
| orët fikse 15:15 / 15:30 / 17:00 çdo ditë pune (para) | 137 |
| kalendari i vërtetë (v1.1-cal) | 47 |

## Hipotezat (secila veçmas mbi v1.1-cal, pa tuning)
- **H1a wick**: qiriri M5 që merr pool-in mbyllet përsëri brenda nivelit; përndryshe s'ka sweep.
- **H1b Type 7 / TBS**: qiriri M5 që merr pool-in mbyllet përtej nivelit, dhe qiriri M5 pasues mbyllet përsëri brenda; sweep-i nis atëherë.
- **H2 pa mur**: në momentin e urdhrit s'ka FVG H1/H4 të pambushur (asnjë qiri s'ka hyrë në të) në drejtim të kundërt mes hyrjes dhe TP-së.
- **H3 bias CRT ditor**: dje çmimi kaloi nën low-in e pardjeshëm → mbyllje mbi të = vetëm BUY sot, poshtë tij = vetëm SELL; pasqyra për high-in. Kur bien ndesh ose mungojnë, pa filtër.
- **H4 First Presented FVG**: në 08:30–09:00, 14:00–14:30, 20:30–21:00 MT5, FVG-ja e parë M1 me të tre qirinjtë brenda dritares; tregtohet vetëm kur një pool (cilido) u mor në 60 minutat para qiririt të saj të parë dhe qiriri i mesëm ka trup ≥ 2×ATR10 M1. Drejtimi = i FVG-së. Hyrja, SL, TP dhe afati si te v1.1.

## Rregulli i vendimit
Rregulli i vendimit, i deklaruar para ekzekutimit (ai i Phase 1): vendim vetëm mbi in-sample; fiton expectancy-ja më e lartë mes v1.1-cal dhe H1a, H1b, H2, H3, H4 (secila veçmas mbi v1.1-cal) me të paktën 150 trade. Vetëm fituesi ekzekutohet një herë mbi out-of-sample (2020–2022, i paparë), me portën.

## In-sample
| variant | trades | trades/day | win % | expectancy R | PF | max DD R | losing streak | % months + | fill % | total R |
|---|---|---|---|---|---|---|---|---|---|---|
| v1.1-cal | 657 | 0.65 | 31.1 | -0.178 | 0.74 | 126.6 | 13 | 31.2 | 49.8 | -116.8 |
| H1a wick (mbyllje brenda nivelit) | 483 | 0.48 | 31.7 | -0.162 | 0.76 | 86.5 | 14 | 35.4 | 51.9 | -78.1 |
| H1b Type 7 / TBS | 215 | 0.21 | 31.2 | -0.168 | 0.76 | 37.9 | 12 | 37.5 | 53.6 | -36.2 |
| H2 pa mur H1/H4 | 600 | 0.59 | 32.2 | -0.153 | 0.77 | 101.4 | 11 | 31.2 | 49.3 | -91.6 |
| H3 bias CRT ditor | 400 | 0.4 | 30.8 | -0.194 | 0.72 | 84.8 | 13 | 25.0 | 52.8 | -77.7 |
| H4 First Presented FVG | 112 | 0.11 | 34.8 | -0.049 | 0.93 | 30.2 | 9 | 33.3 | 86.2 | -5.4 |

Si mbaruan urdhrat (in-sample):

|  | v1.1-cal | H1a wick (mbyllje brenda nivelit) | H1b Type 7 / TBS | H2 pa mur H1/H4 | H3 bias CRT ditor | H4 First Presented FVG |
|---|---|---|---|---|---|---|
| SL | 453 | 330 | 148 | 407 | 277 | 73 |
| TP | 204 | 153 | 67 | 193 | 123 | 39 |
| daily limit | 78 | 25 | 4 | 56 | 14 | 0 |
| expired | 276 | 209 | 85 | 267 | 170 | 3 |
| fill outside the time filter | 28 | 18 | 9 | 28 | 18 | 0 |
| first test missed | 233 | 160 | 72 | 220 | 127 | 14 |
| news excluded | 47 | 36 | 16 | 45 | 28 | 1 |

H4: si përfunduan dritaret (7 vite):

|  | sa |
|---|---|
| middle candle body < 2 ATR10(M1) | 2943 |
| no pool taken in the 60 min before | 2117 |
| order | 260 |
| price inside the zone | 19 |
| SL too far | 2 |

**Fitoi rregulli:** `H2 pa mur H1/H4`.

## Out-of-sample 2020–2022 (vetëm fituesi, një herë)
| variant | trades | trades/day | win % | expectancy R | PF | max DD R | losing streak | % months + | fill % | total R |
|---|---|---|---|---|---|---|---|---|---|---|
| H2 pa mur H1/H4 | 522 | 0.67 | 33.9 | -0.152 | 0.77 | 83.4 | 13 | 36.1 | 51.0 | -79.5 |

### Porta për Phase 2
| kushti | vlera | duhet | kaloi |
|---|---|---|---|
| expectancy (R/trade) | -0.152 | >= +0.15 | JO |
| profit factor | 0.77 | >= 1.25 | JO |
| trades | 522 | >= 100 | PO |
| max drawdown (R) | 83.4 | <= 15 | JO |
| positive months % | 36.1 | >= 60 | JO |

**Porta: NUK KALOI.**

## Vetëm info, in-sample: v1.1-cal sipas orës së mbushjes (MT5)
|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| 14:00–14:30 | 9 | 22.2 | -0.393 | -3.5 |
| 15:00–15:30 | 19 | 26.3 | -0.288 | -5.5 |
| 16:00–16:30 | 23 | 39.1 | 0.09 | 2.1 |
| 15:30–18:00 | 102 | 39.2 | 0.088 | 9.0 |

## Vetëm info, in-sample: mbushjet ±30 min nga lajmet e vërteta, po të mos përjashtoheshin
|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| të tjerat | 655 | 31.0 | -0.179 | -117.5 |
| ±30 min nga lajmet | 47 | 27.7 | -0.245 | -11.5 |

## Shënime (pas ekzekutimit, pa ndryshuar asgjë)

**Interpretimet:**
- **H1b:** sweep-i nis në mbylljen e qiririt pasues, dhe X llogaritet nga qiriri që mori pool-in.
- **H2:** "i pambushur" = asnjë qiri nuk ka hyrë në FVG nga mbyllja e qiririt të tretë deri te urdhri, si statusi
  "unfilled" në `core/`.
- **H4:**
  - merret vetëm FVG-ja e parë e dritares; nëse ajo nuk i plotëson kushtet, dritarja mbetet pa trade;
  - "një pool" = cilido pool i v1, nga cilado anë;
  - drejtimi = drejtimi i FVG-së.

**Çfarë tregojnë numrat:**
- **Asnjë variant nuk del pozitiv.** Më e mira in-sample, H4 (−0.049R), ka vetëm 112 trade, ndaj rregulli nuk e lejonte.
  Nga 7 vitet, H4 dha vetëm 260 urdhra: shumicën e dritareve i ndali kushti i trupit ≥ 2×ATR10 M1.
- **H2 humb njësoj in-sample (−0.153R) dhe out-of-sample 2020–2022 (−0.152R).** Humbja nuk është zhurmë: v1.1 me
  filtrat e saj humb rreth 0.15R për trade pas kostove, në 7 vite dhe në dy periudha të ndryshme.
- **Kalendari i vërtetë ndal 47 mbushje, orët fikse ndalnin 137.** NY-ja tani testohet si live. Ato 47 mbushje,
  po të lejoheshin, do të jepnin −0.245R secila (−11.5R gjithsej), pra përjashtimi i lajmeve ndihmon.
- **Ora e mbushjes (vetëm info):**
  - 15:30–18:00 MT5 del pak pozitive in-sample: +0.088R, 102 trade;
  - 14:00–14:30 (9 trade) dhe 15:00–15:30 (19 trade) dalin negative;
  - nuk është rregull dhe nuk u përdor për asnjë vendim.

