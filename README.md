# IC Markets Live Data — çmime live për XAUUSD dhe BTCUSD

Ky server (në Railway) lexon çmimet e sakta nga llogaria jote IC Markets në cTrader dhe ia jep Gemini-t si
*connector* (MCP). Nuk tregton kurrë. Përveç çmimeve, bën vetëm një gjë: kur ILOS-i lë një plan, i dërgon përdoruesit në Telegram HYR TANI me SL dhe TP-të.

| Tool | Çfarë kthen |
|---|---|
| `get_prices` | Bid, Ask dhe spread tani për XAUUSD dhe BTCUSD, me orën UTC, Tiranë, New York dhe MT5 |
| `get_market_data` | Qirinjtë (Bid OHLC + volum tik-esh) të XAUUSD ose BTCUSD, çmimin tani dhe nivelet LEVELS |
| `watch_setup` | Vetëm për ILOS-in. PLAN: ndjek zonën dhe dërgon një mesazh në Telegram, **HYR TANI** me SL dhe TP1–TP3, te hyrja e rafinuar: brenda zonës boti gjen supply-n e freskët M5 (demand-in për BUY), nga FVG-ja deri te maja ku nisi rënia, e paprekur kur u bë plani. Pastaj pret një qiri M1 (M5 për BTCUSD) që e refuzon me wick (të paktën 40% e qiririt) dhe mbyllet brenda saj. SL-ja e trade-it vendoset pak përtej wick-ut. TP-të, nga më i afërti: swing-u i fundit M1, mbështetja ku një FVG bullish M5 përputhet me një rezistencë M30 të thyer (RBS), pastaj targetet e ILOS-it. Plani bie vetëm kur një qiri M5 mbyllet përtej SL-së së ILOS-it: wick-u përtej zonës është sweep. Pas HYR TANI, nëse reagimi formon një QM M1 (koka = wick-u i hyrjes, MSS nën low-in mes supit dhe kokës), vjen një mesazh i dytë: **SELL/BUY LIMIT** te trupi i supit, SL mbi kokë; nëse nuk mbushet brenda 2 orësh, vjen mesazhi për ta anuluar. CONFIRMED: kontrollon çmimin live kur Gemini mbaron analizën — nëse është ende afër hyrjes dërgon HYR TANI menjëherë, përndryshe pret ritestimin e zonës |
| `log_no_trade` | Vetëm për ILOS-in: regjistron NO TRADE-n dhe kontrollon në heshtje nëse çmimi arriti DOL-in brenda 24 orëve |

Çdo PLAN, hyrje dhe NO TRADE shkon në një ditar. Hyrjet ndiqen në M1, me mesazh në Telegram te çdo TP (te TP1: lëvize SL-në në BE), te SL-ja ose te BE-ja, dhe
**të dielën në 21:00** (ora e Tiranës) vjen një raport i vetëm në Telegram: TP1/TP2/TP3 dhe SL-të, R-ja me dalje te
çdo TP, dhe ndarja sipas simbolit, drejtimit, zonës, llojit të zonës, sesionit dhe conviction-it.

`get_market_data`:
- **Timeframe-t:** MN1, W1, D1, H4, H1, M30, M15, M5, M1 (default: D1, H4, H1, M15, M5, M1).
- **Ora e qirinjve:** `new_york` (default), `mt5_server` (boshti kohor i grafikëve MT5), `utc`, `tirana`.
- **Qirinjtë:** janë të njëjtët si në grafikët MT5 të IC Markets. Dita hapet 17:00 New York, java të dielën 17:00
  New York. Qiriu i fundit i çdo timeframe është ai që po formohet, i shënuar me `*`.
- **LEVELS:** nivelet e llogaritura saktë nga qirinjtë, që Gemini të mos i kërkojë vetë nëpër qindra rreshta:
  - dita: open/high/low, PDH/PDL, PWH/PWL, open-i i mesnatës së New York-ut, Asia / London / NY AM;
  - për W1, D1, H4, H1, M15 dhe M5: swing high/low të paprekur (BSL/SSL), equal highs/lows (EQ×n), FVG të hapura
    (të paprekura ose pjesërisht të mbushura), order block-et dhe breaker-at (me statusin "untouched"/"tapped") dhe
    SWEEP/BREAK-et e fundit.

## `get_sniper_context` (lidhja `/raw/`, për Claude me skill-in gold-sniper-entry)
Një thirrje e vetme, ~1 s me historinë në cache, kthen një JSON kompakt (~10–13 KB) me të gjithë numrat e analizës
snajper, të llogaritur nga qirinjtë Bid të IC Markets, në orën MT5. Kështu Claude nuk i rishkruan qirinjtë në CSV.
Përmbajtja:
- meta, ATR14 (H1/M15/M5) dhe ADR5;
- nivelet PDH/PDL, PWH/PWL, PMH/PML, mesnata dhe sesionet;
- pool-et me "taken"/"untaken": swing-et e paprekura, EQH/EQL, numrat e rrumbullakët;
- PDA-të për H4–M1: FVG me CE dhe kuadrantet, OB, breaker, propulsion, rebalance;
- strong zones, struktura (BOS/MSS) dhe premium/discount;
- day_bias (Judas / mesnata) dhe runs_today;
- zero_float: statistika e testit të parë mbi M5 të 20 ditëve të fundit, me hyrjen e rekomanduar e* = p30;
- lajmet USD me impakt të lartë;
- me `check_order`, statusi i një limit-i: untouched / filled / first_test_missed (anuloje) / expired.

Përkufizimet janë te paketa `core/`, e njëjta që do të përdorë boti, që boti dhe Claude të shohin të njëjtët numra.
Lajmet vijnë nga kalendari publik i ForexFactory (`NEWS_URL`, ose `off`); kur nuk lexohet, JSON-i thotë
`news_status: unavailable`, kurrë "s'ka lajme".

## Boti snajper XAUUSD (`docs/TASK_bot.md`)
Boti punon brenda këtij serveri, pa shërbim të dytë në Railway. **Nuk vendos asnjë urdhër:** kodi i urdhrave nuk
ekziston dhe `config.yaml` ka `trading.enabled: false`.

**Strategjia v1.1** (`strategy/` mbi `core/`, `config.yaml`) është e njëjta në backtest dhe live:
1. Merret një pool likuiditeti: PDH/PDL, Asian, London KZ, NY KZ i mëparshëm, swing M15 ose EQH/EQL.
2. Një mbyllje M5 thyen swing-un e kundërt para X-it (CHoCH), brenda 12 qirinjve, me një qiri displacement.
3. Limit-i vendoset **0.10×ATR(M15) para** buzës së afërt të FVG-së së parë të pambushur (M15), kurrë më thellë.
4. SL vendoset përtej skajit të largët të FVG-së, TP në 2R.
5. Të gjitha nivelet llogariten në **Bid** për të dyja anët. Për MT5: BUY hyrja + spread; SELL SL dhe TP + spread.
6. **Testi i parë** gjykohet me qirinj M5 të mbyllur: një M5 erdhi brenda 0.2×ATR pa e mbushur, një M5 më vonë u
   largua 0.5×ATR, dhe atëherë limit-i anulohet. Limit-i anulohet edhe kur skadon (120 min).
7. Asnjë mbushje ±30 min nga lajmet USD me impakt të lartë.
8. Koha: çdo orë përveç NY Lunch (19–20 MT5) dhe 23:00–01:00. Dritaret V17 janë kontekst, jo filtër:
   - London OR, NY OR, PM OR dhe Last Hour;
   - macro-t ICT ±10 min;
   - kill zone-t dhe Silver Bullet-et.

   Ato dalin te kandidati dhe te `meta.window`.

**Modi hibrid (§6H)** kontrollon në çdo mbyllje M5. Kur gjen një kandidat, e filtron:
- duhet të mund të mbushet brenda orarit;
- jo në NY lunch;
- asnjë lajm i fortë ±30 min;
- maksimum 6 në ditë, 20 min pushim mes tyre, një herë për sweep.

Pastaj zgjon task-un tënd të Claude-it me kandidatin: nivelet Bid, çmimet MT5, dritaret V17 dhe dritaret e lajmeve ku
nuk duhet mbushje. Me të shkon edhe një `get_sniper_context`. Claude e kontrollon dhe ta dërgon në Telegram me tool-in
**`send_telegram`** (vetëm te chat-i yt, maksimum 20 mesazhe në orë).

Çdo kandidat, thirrje, përgjigje e Claude-it dhe çfarë bëri çmimi pas saj shkruhen te `/data/hybrid.jsonl`, me
`strategy_version`. Boti regjistron edhe spread-in live sipas orës (`/raw/<MCP_SECRET>/spreads`).

**`bot_status`** (read-only, te lidhja IC Markets Raw Data) tregon gjendjen e botit:
- kur bëri hapin e fundit M5, dhe gabimin e fundit nëse pati;
- kandidatët e sotëm: ora, BUY/SELL, pse u ndal ose nëse shkoi te Claude;
- thirrjet e sotme te Claude: ok me `session_url`, ose gabimi;
- sa thirrje kanë mbetur sot.

Kur një thirrje te Claude dështon (gabim HTTP ose timeout), vjen në Telegram:
"Boti: thirrja e Opus-it dështoi – <gabimi>".

**Çdo të hënë në 08:00 (ora e Durrësit)** vjen në Telegram raporti i javës:
- sa kandidatë pati, sa pranoi dhe sa refuzoi Claude;
- R-ja e të pranuarve, e të refuzuarve dhe e të gjithëve;
- e njëjta ndarje sipas dritareve V17.

Raporti i parë vjen të hënën pas deploy-it.

**Si ta lidhësh Claude-in (një herë):**
1. Hap **claude.ai/code/routines** → scheduled task i ri: modeli Opus, konektori **IC Markets Raw Data**. Ngjit
   prompt-in e seksionit 6H te `docs/TASK_bot.md`.
2. Shto një **API trigger**. Kopjo URL-në dhe token-in `sk-ant-oat01-…`: tregohet vetëm një herë.
3. Në Railway → Variables shto `CLAUDE_TASK_URL` dhe `CLAUDE_TASK_TOKEN`. Pa to, kandidatët vetëm regjistrohen.

**Phase 1, backtest-i, që bëhet offline, jo në Railway:**
1. Instalo: `pip install -r requirements-backtest.txt`.
2. Shkarko 24 muaj M1 me `RAW_URL=https://<domain>/raw/<MCP_SECRET> python -m backtest.download 24`.
   Të dhënat vijnë nga cTrader përmes serverit, ruhen në Parquet te `backtest/data/` dhe shkarkimi rifillon aty ku u ndal.
3. Nis backtest-in: `RAW_URL=… python -m backtest.run`.
4. Raporti del te `report/out/REPORT.md` dhe `report/out/report.html`.
5. Për një kontroll të vetëm të konfigurimit të `config.yaml` (pa variante, pa zgjedhje), nis
   `python -m backtest.run check`. Raporti del te `report/out/v<versioni>/`.

Raporti përmban:
- tabelën e çdo varianti (in-sample);
- variantin e zgjedhur me rregullin e deklaruar që më parë dhe rezultatin e tij out-of-sample, të ekzekutuar një herë;
- portën për Phase 2, float-in (MAE), ndarjet dhe spread-in;
- walk-forward-in, shembujt e referencës dhe 20 trade në grafik.

**Phase 2 (demo) dhe Phase 3 (live)** nuk janë ndërtuar. Phase 2 fillon vetëm kur shkruan "go Phase 2", dhe vetëm
nëse porta kalon.

## Përdorimi në Gemini
- Me çdo skill: `@emri-i-skill-it @IC Markets Live Data XAUUSD`.
- Me çdo prompt: `@IC Markets Live Data sa është ari tani?`.
- **ILOS v1** (`skill/ilos-v1`): ILOS-i origjinal, me logjikë të paprekur, plus dy shtojca: çmimet nga live data
  (qirinjtë dhe LEVELS) dhe një kopje e shkurtër e raportit (drejtimi, DOL, entry zone, Zero Float, BSL/SSL…).
  `@ilos-v1 @IC Markets Live Data XAUUSD`.
- **ILOS v1 screenshot** (`skill/ilos-v1-screenshot`): vetëm me screenshot-e; jep një urdhër SELL/BUY LIMIT (zona,
  SL, TP1–TP3, RR) ose NO TRADE me arsyen. `@ilos-v1-screenshot XAUUSD` + 6 screenshot-e.

## Instalimi
### 1. cTrader Open API (një herë)
1. Hyr te <https://openapi.ctrader.com> me cTrader ID-në e IC Markets → **Applications → Add new app**.
   Prit derisa aplikacioni të aprovohet.
2. **Credentials** → kopjo **Client ID** dhe **Secret**.
3. **Playground** → scope **Account info** (vetëm lexim) → **Get token** → kopjo **Access token** dhe
   **Refresh token**.

### 2. Railway
1. **Deploy from GitHub repo** → `live-data-for-gemini-mcp`, dega `claude/wizardly-keller-kal05c`.
2. **Variables**:

   | Variabla | Vlera |
   |---|---|
   | `MCP_SECRET` | 20+ shkronja/numra të rastësishëm; janë pjesë e linkut |
   | `CTRADER_CLIENT_ID` | Client ID |
   | `CTRADER_CLIENT_SECRET` | Secret |
   | `CTRADER_ACCESS_TOKEN` | Access token |
   | `CTRADER_REFRESH_TOKEN` | Refresh token |
   | `DATA_DIR` | `/data` |
   | `CTRADER_ACCOUNT_ID` | opsionale: numri i llogarisë; bosh = llogaria e parë **live** |
   | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | për HYR TANI: token-i nga @BotFather, ID-ja nga @userinfobot |
   | `NEWS_URL` | opsionale: kalendari i lajmeve për `get_sniper_context` (default: ForexFactory; `off` = pa lajme) |
   | `CLAUDE_TASK_URL`, `CLAUDE_TASK_TOKEN` | për modin hibrid: URL-ja dhe token-i i API trigger-it të scheduled task-ut të Claude-it |

3. **Attach Volume** me mount path `/data`. Aty ruhet token-i i rinovuar: cTrader e ndryshon çdo ~30 ditë dhe
   serveri e rinovon vetë.
4. **Settings → Networking → Generate Domain**.

Linku për Gemini: `https://<domain>/mcp/<MCP_SECRET>`. Për një AI që analizon vetë, pa asnjë metodë (p.sh. Claude), përdor `https://<domain>/raw/<MCP_SECRET>`: jep vetëm çmimet dhe qirinjtë e çdo simboli të llogarisë IC Markets (ar, kripto, forex, indekse si US30), pa LEVELS dhe pa tool-et e ILOS-it. Mos e ndaj: kushdo me të lexon çmimet (tregtim nuk bëhet
dot).

### 3. Gemini
Në **gemini.google.com** (në web): **Settings → Connectors → Connect to an MCP server** → ngjit linkun → **Next** →
**Connect**. Pastaj punon edhe në telefon. Google kërkon që **History/Activity** të jetë ON.

Kontroll i shpejtë i serverit: `https://<domain>/health`.

## Test
`pip install -r requirements.txt && python test_main.py && python test_core.py && python test_bot.py` (pa llogari cTrader).
`test_core.py` kontrollon përkufizimet me qirinj sintetikë dhe me qirinjtë realë XAUUSD të 01–02 dhjetorit te
`fixtures/`.
