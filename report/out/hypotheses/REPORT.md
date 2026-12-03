# Hipotezat H5 / H6 / H7 kundrejt v1.1

Të njëjtat 24 muaj: in-sample 12-01 00:00 → 04-01 00:00 (342 ditë), out-of-sample → 12-02 19:40 (175 ditë). Secila hipotezë vetëm mbi v1.1, pa tuning.

- **H5**: BUY vetëm kur buza e poshtme e FVG-së është ≤ 50% e këmbës nga X te high-i më i lartë para urdhrit (SELL pasqyrë). Hyrja, SL, TP si v1.1.
- **H6**: Seek & Destroy: ditët kur 09:00–12:00 mori edhe high-in edhe low-in e Asian range (02:00–07:00) → pa mbushje 14:00–18:00. U gjetën 20 ditë të tilla në 24 muaj. ("Pa hyrje të reja" = pa mbushje.)
- **H7**: pa mbushje 18:00–20:30 MT5, në vend të 19:00–20:00.

## Rregulli i vendimit
Rregulli i vendimit, i deklaruar para ekzekutimit (ai i Phase 1): vetëm mbi muajt in-sample, fiton expectancy më e lartë mes v1.1 dhe H5 / H6 / H7 (secila veçmas mbi v1.1) që kanë të paktën 150 trade. Vetëm fituesi ekzekutohet një herë mbi out-of-sample, me portën. Out-of-sample i të tjerave mbetet i paparë, që të mbetet i pastër për teste të ardhshme.

## In-sample
| variant | trades | trades/day | win % | expectancy R | PF | max DD R | losing streak | % months + | fill % | total R |
|---|---|---|---|---|---|---|---|---|---|---|
| v1.1 | 179 | 0.52 | 34.1 | -0.061 | 0.91 | 16.7 | 8 | 37.5 | 40.4 | -10.9 |
| H5 FVG në discount/premium të këmbës | 140 | 0.41 | 32.9 | -0.091 | 0.86 | 23.0 | 9 | 37.5 | 40.0 | -12.8 |
| H6 Seek & Destroy (pa mbushje 14–18) | 179 | 0.52 | 34.1 | -0.061 | 0.91 | 16.7 | 8 | 37.5 | 40.4 | -10.9 |
| H7 lunch 18:00–20:30 | 173 | 0.51 | 35.3 | -0.028 | 0.96 | 12.4 | 8 | 43.8 | 39.1 | -4.9 |

Si mbaruan urdhrat (in-sample):

|  | v1.1 | H5 FVG në discount/premium të këmbës | H6 Seek & Destroy (pa mbushje 14–18) | H7 lunch 18:00–20:30 |
|---|---|---|---|---|
| SL | 118 | 94 | 118 | 112 |
| TP | 61 | 46 | 61 | 61 |
| daily limit | 23 | 7 | 23 | 23 |
| expired | 92 | 80 | 92 | 92 |
| fill outside the time filter | 16 | 14 | 16 | 22 |
| first test missed | 83 | 65 | 83 | 83 |
| news excluded | 50 | 44 | 50 | 50 |

**Fitoi rregulli:** `H7 lunch 18:00–20:30`.

## Out-of-sample (vetëm fituesi, një herë)
| variant | trades | trades/day | win % | expectancy R | PF | max DD R | losing streak | % months + | fill % | total R |
|---|---|---|---|---|---|---|---|---|---|---|
| H7 lunch 18:00–20:30 | 87 | 0.5 | 26.4 | -0.246 | 0.67 | 31.7 | 12 | 33.3 | 41.4 | -21.4 |

### Porta për Phase 2
| kushti | vlera | duhet | kaloi |
|---|---|---|---|
| expectancy (R/trade) | -0.246 | >= +0.15 | JO |
| profit factor | 0.67 | >= 1.25 | JO |
| trades | 87 | >= 100 | JO |
| max drawdown (R) | 31.7 | <= 15 | JO |
| positive months % | 33.3 | >= 60 | JO |

**Porta: NUK KALOI.**

## Vetëm info: v1.1 sipas orës së mbushjes (MT5)
Pa rregull dhe pa vendim; dritaret mbivendosen (15:30–18:00 përfshin 16:00–16:30).

**in-sample**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| 14:00–14:30 | 3 | 0.0 | -1.0 | -3.0 |
| 15:00–15:30 | 0 | 0 | 0 | 0 |
| 16:00–16:30 | 6 | 50.0 | 0.414 | 2.5 |
| 15:30–18:00 | 8 | 37.5 | 0.06 | 0.5 |

**out-of-sample**

|  | trades | win % | expectancy R | total R |
|---|---|---|---|---|
| 14:00–14:30 | 2 | 50.0 | 0.423 | 0.8 |
| 15:00–15:30 | 0 | 0 | 0 | 0 |
| 16:00–16:30 | 2 | 100.0 | 1.926 | 3.9 |
| 15:30–18:00 | 3 | 66.7 | 0.951 | 2.9 |

## Shënime (pas ekzekutimit, pa ndryshuar asgjë)

- **H6 nuk ndryshoi asnjë trade.** Në 24 muaj, v1.1 ka vetëm 25 mbushje në 14:00–18:00, dhe asnjëra nuk bie në 20
  ditët Seek & Destroy. H6 nuk mund të testohet me këto të dhëna: as pa përjashtimin e lajmeve nuk do të kishte më
  shumë se 2 mbushje në ato orë.
- **Pse v1.1 mbushet kaq rrallë në NY në backtest:** pa kalendar historik, përjashtimi i lajmeve (±30 min) përdor
  orët fikse USD 15:15, 15:30 dhe 17:00 çdo ditë pune (dosja, §3.10). Kjo bllokon 14:45–16:00 dhe 16:30–17:30 çdo
  ditë dhe heq 69 mbushje (14:00–18:00) në 24 muaj; prandaj 15:00–15:30 ka 0 trade. Live, boti përdor kalendarin e
  vërtetë, pra bllokon vetëm ditët me lajme. Backtest-i dhe live ndryshojnë pikërisht në seancën e NY-së. Me një
  kalendar historik CSV (ora, monedha, impakti), backtest-i mund ta përdorë atë, siç e lejon dosja.
- **H5** ra nën 150 trade in-sample (140), ndaj rregulli nuk e lejonte, edhe pse expectancy-ja e tij ishte gjithsesi
  më e ulët se v1.1.
- **Krahasimi out-of-sample i H7 me v1.1** (−0.246R kundrejt −0.271R) është vetëm informativ: out-of-sample i v1.1
  ishte parë tashmë në kontrollin e v1.1.

