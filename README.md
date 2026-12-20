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

## V11 original në Claude dhe Gemini (lidhja `/raw/`)
**Parimi:** boti është asistenti i kirurgut. Ai përgatit gjithë kontekstin dhe analizën me nivele të sakta, dhe
tregon çfarë mungon. Kirurgu është AI-ja, Claude ose Gemini, dhe ai merr vendimin: TRADE ose NO TRADE, PDA-në,
modelin, entry/SL/TP dhe alarmet.

Lidhja `https://<domain>/raw/<MCP_SECRET>` ka katër tool-e:
- `get_prices`: Bid, Ask, spread dhe ora (UTC, Tiranë, New York, MT5);
- `get_market_data`: qirinjtë e çdo simboli të llogarisë, nga MN1 deri M1, të njëjtët si në MT5;
- **`get_v11_data`** (vetëm lexim): ICT Sniper V11 i matur nga serveri mbi qirinjtë live (`v11/`), në një JSON të
  vetëm (~22 KB, rreth 2–4 sekonda);
- **`set_alarms`**: alarmet në Telegram që vendos AI-ja.

Çfarë mat serveri, pa vendosur asgjë:
- **Ora dhe kontrollet:**
  - ora ET, Kill Zones, makrot, Time Distortion dhe dritarja e radhës e modeleve;
  - kontrollet D–I: ATH nga e gjithë historia mujore, gap-et NDOG/NWOG, dita me range të madh.
- **Struktura:**
  - bias-i D1/H4/H1 dhe M15/M5, me BOS/MSS;
  - `structure_breaks`: mbyllja e saktë që e thyen strukturën në çdo TF;
  - premium/discount dhe OTE.
- **PDA-të sipas TF-ve:**
  - FVG nga trupat e qirinjve, me fill % dhe statusin V11;
  - inversion FVG, OB me CISD, breaker, mitigation, rejection dhe suspension block, BPR;
  - mosha dhe immediate rebalance.
- **Swing point-et:** i fundit bullish dhe i fundit bearish në çdo TF, me ekstremin ku shkon SL-ja.
- **Likuiditeti:**
  - PDH/PDL, PWH/PWL, Asian Range me SD, London/NY AM;
  - BSL/SSL, EQH/EQL, dhe çfarë është marrë sot;
  - RTH ORG.
- **Sesioni:** Judas swing, referenca 6:30, opening ranges me First Presented FVG, Silver Bullet, Lunch Macro,
  PM inversion dhe profili i ditës.
- **Për LONG dhe SHORT:**
  - `confirmations`: M1–M4 dhe S1–S7 të matura, ✓/✗ me arsyen;
  - `model_criteria`: çfarë i mungon secilit model të SECTION 5;
  - `missing`: çfarë mungon, me nivelin ose orën e saktë, gati për alarm.
- **Lajmet:** lajmet USD me ndikim të lartë.

**Pa orare, XAU dhe BTC:** sipas rregullit tënd, për XAUUSD dhe BTCUSD nuk përmendet asnjë orë dhe asnjë Kill Zone,
që AI-ja të mos i marrë si bllokim:
- **Te `get_v11_data`:** mungojnë Kill Zones, makrot, Time Distortion, CHECK F/I, M3/M4, Silver Bullet, Opening
  Range, Model 2, Lunch, PM dhe profili i ditës. Mbetet vetëm ora e të dhënave (`time.et`).
- **Te skill-i V11:**
  - u hoqën STEP 0, CHECK F/I, M3/M4 (të detyrueshmet bëhen 2/2) dhe STEP 3/4 e orarit;
  - u hoqën Silver Bullet, Model 2, rreshtat e Kill Zone te tabela, iron rules dhe checklist-i i orës;
  - mbeten Asian Range, Judas, SD dhe OTE, sepse janë nivele.
- **Te alarmet:** planet plotësohen në çdo orë, dhe mesazhi nuk përmend Kill Zone.

Simbolet e tjera e mbajnë V11 të plotë.

Pragjet që V11 i lë të hapura janë te fusha `rules`. Entry/SL/TP nuk i jep serveri: i ndërton AI-ja nga këto
nivele të sakta.

**Alarmi në Telegram pas një NO TRADE: plane të plota, jo kushte të veçanta.**
- **Kush e vendos:** AI-ja shkruan "WHAT WE WAIT FOR" si plane dhe thërret `set_alarms`. Plani është setup-i që do
  ta merrte, me:
  - modelin;
  - **të gjitha** kushtet që mungojnë për TRADE, me radhë (çmimi kalon një nivel, ose qiriu M5/M15/H1/H4/D1
    mbyllet përtej një niveli);
  - invalidimin;
  - entry/SL/TP me RR ≥ 1:2.
- **Kontrolli:** serveri refuzon planin e gabuar (RR nën 1:2, SL/TP në anën e gabuar, kusht që është tashmë i
  vërtetë). Çdo 30 sekonda e ndjek planin: çdo kusht duhet të ndodhë pas të mëparshmit, dhe për arin i fundit
  në çdo orë për XAU dhe BTC (pa rregulla orari).
- **Mesazhi:** vjen vetëm kur plani plotësohet i tëri: "Plani SHORT u plotësua", me kushtet dhe orët, entry/SL/TP,
  Bid-in, Kill Zone-n dhe "Kopjoje… dërgoja Claude-it ose Gemini-t". Po ndodhi invalidimi më parë, vjen "Plani u
  anulua — s'ka nevojë të kthehesh".
- **Kur e ngjit:** AI-ja kontrollon planin e vet mbi të dhënat e reja dhe jep TRADE me të. E refuzon vetëm për një
  rregull që plani nuk mund ta dinte, dhe e emërton.
- **Kohëzgjatja:** planet ndiqen deri te mbyllja ditore (17:10 ET). Nëse ajo është më pak se 6 orë larg, deri te
  mbyllja e ditës pas saj. Ruhen në `state.json`. `set_alarms` me listë bosh i fshin (pas një TRADE).
- **Konfigurimi:** përdoren të njëjtat `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`.
- **Leja në Claude:** `set_alarms` shkruan, prandaj Claude mund të kërkojë leje një herë. Zgjidh "Always allow".

Skill-i **`skill/v11-original`** është teksti origjinal i V11, i pandryshuar. Në krye ka vetëm një bllok të shkurtër:
- kur shkruan "xau" ose "btc", thërret `get_v11_data` një herë;
- çdo fushë e JSON-it lidhet me hapin ose seksionin e V11;
- vendimi dhe entry/SL/TP janë të AI-së;
- NO TRADE: "WHAT WE WAIT FOR" dhe `set_alarms`;
- TRADE: `set_alarms` me listë bosh;
- vetëm nëse thirrja dështon, kthehet te qirinjtë (`get_market_data`).

Si ta përdorësh:
1. **Claude:** ngarko `v11-original.zip` te Skills, dhe zëvendëso versionin e vjetër. Si konektor përdor lidhjen
   raw. Shkruaj `xau` ose `btc`.
2. **Gemini:** vendos tekstin e skill-it te udhëzimet e Gem-it. Si konektor përdor lidhjen raw, jo `/mcp/`. Shkruaj
   `xau` ose `btc`.

## Gemini Gem `alpha-hunter` (Alpha Hunter v3)
`skill/alpha-hunter/SKILL.md` është versioni i përshtatur për Gemini i prompt-it të bashkëngjitur Alpha Hunter v3; `source-prompt.txt` ruan tekstin origjinal, ndërsa `skill/alpha-hunter.zip` është paketa. Prompt-i përshtatet nga screenshots/GPT-4 Vision te qirinjtë live të IC Markets (`get_market_data`) dhe kërkon prova nga qirinj të mbyllur, çmime të mbështetura nga të dhënat, dhe vetëm JSON të vlefshëm. Kur nuk ka setup të vlefshëm kthen `[{"no_setup":true,"reason":"..."}]`. Nuk dërgon alarme dhe nuk vendos urdhra.

Në Gemini krijo një Gem dhe kopjo përmbajtjen e `skill/alpha-hunter/SKILL.md` te **Instructions**. Lidhe Gem-in me **IC Markets Raw Data** nëpërmjet MCP raw endpoint-it ekzistues. Nxitja: `alpha xau` ose `alpha btc`. Kjo skill është veçmas nga `sniper-json`, V11 dhe `master-v6`.

## Skill-i `sniper-json` (SMC/ICT, dalje JSON)
`skill/sniper-json` është prompt-i yt "ultra-high-probability sniper setup", me tekstin origjinal të pandryshuar.
Në krye ka vetëm një bllok të shkurtër që i zëvendëson screenshot-et me të dhënat live:
- **Thirrja:** një thirrje `get_market_data(symbol, "H4,H1,M30,M15,M5,M1", bars 120, new_york)` te lidhja raw. Jep
  Bid/Ask/spread dhe qirinjtë, pa asnjë llogaritje, dhe AI-ja lexon vetë strukturën. Merr ~3 sekonda dhe ~37 KB.
- **Nxitja:** `json xau`, `json btc`, ose `json` me një simbol tjetër. `xau` / `btc` pa "json" mbetet për V11.
- **Përgjigjja:** vetëm JSON-i i seksionit 14.

## Skill-i `master-v6` (MULTISNIPER07 v6.0)
`skill/master-v6` është master v6 yt (versioni i fundit nga Gemini, `master-v6_1`), me tekstin origjinal të
pandryshuar. Në krye ka katër shtesa: të dhënat live, dy skenarë te çdo NO TRADE, 5 rregullat e Sniper Precision
(Zona Reale), dhe boti i Telegram-it.
- **Thirrja:** `get_market_data(symbol, "W1,D1,H4,H1,M15,M5,M1", bars 120, new_york)` te lidhja raw. Ora e saj
  zëvendëson `user_time_v0`.
- **Nxitja:** `v6 xau`, `v6 btc`, ose `v6` me një simbol tjetër.
- **Përgjigjja:** Formati A (Zero Float), ose NO TRADE me Skenarin 🅰️ dhe 🅱️ (një Zonë Reale secili).
- **Boti (`watch_v6`, `clear_v6`, `get_v6_status`):** pas një NO TRADE, AI-ja i jep serverit të dy skenarët me numrat
  e saktë. Serveri nuk i ndryshon dhe nuk hap urdhra; ndjek çmimin çdo 10 sekonda dhe dërgon në Telegram:
  - 🟡 **ZONA U PREK** në prekjen e parë;
  - 🟢 **HYR TANI (momentum)** kur, pas prekjes, një qiri M1 mbyllet 0.5R jashtë zonës (R = entry − SL), brenda 3
    orëve, para SL-së ose TP1, dhe trendi H4 është në anën e trade-it (mbyllja e fundit H4 përtej asaj 30 qirinj më
    parë). Hyrje e vonë: RR më i vogël, saktësi më e madhe;
  - ⚪ njoftim pa HYR TANI kur momentumi vjen kundër trendit H4;
  - ⛔ **U ANULUA** kur një qiri M5 mbyllet përtej invalidimit, ose çmimi prek SL-në, para hyrjes;
  - ⚪ njoftim sa herë skenari mbyllet pa hyrje (TP1 pa sinjal, pa momentum brenda 3 orëve, pa prekje brenda 24 orëve).
  Asnjë orar. Pas një TRADE, AI-ja thërret `clear_v6`.
- **Pse ky rregull (e matur me qirinjtë realë XAUUSD M1 2020–2026, `backtest/v6_*.py`):**
  - Mbi 29,567 prekje zonash (FVG H1/M15, swing H1, PDH/PDL), modelet e qirinjve nuk i dallojnë setup-et që
    funksionojnë nga ato që dështojnë: engulfing M1 shfaqet te 65% e zonave fituese dhe te 64% e atyre që dështojnë,
    fitili i madh M1 56% / 62%, SMT ar/argjend 18% / 18%. MSS M5, QM dhe "konfirmimi real" e rrisin përqindjen e
    fitores (57–63%), por vetëm sepse hyrja vjen më vonë dhe më afër TP-së. Një rregull pa asnjë model ("çmimi 1R mbi
    zonë") jep 66%. Fitimi mesatar për hyrje mbetet rreth −0.03R pas kostove te të gjitha.
  - Mbi 3,257 Zona Reale (OTE 0.618–0.79 e leg-ut H1, TP = maja e leg-ut): hyrja "+0.5R" në drejtim të trendit H4
    arriti TP-në 59.5% (2020–2023) dhe 59.8% (2024–2026), me RR rreth 0.8; kundër trendit 52% / 50%.
  - Pra boti nuk "vërteton institucionet"; jep një hyrje të vonë që kap TP-në më shpesh, sipas zgjedhjes tënde.

## Komandat private në Telegram

Në të njëjtin chat privat të konfiguruar me `TELEGRAM_CHAT_ID` mund të shkruash:

- `/watch` (ose `/ndjekja`) — watch-et V6/V13, planet ILOS dhe alarmet V11 të regjistruara si aktive,
  plus konfirmimet multi-agent në pritje dhe ndjekjet pas vendimit; tregon ID, drejtim dhe gjendje kur ekzistojnë.
  Burimet tregohen veçmas dhe një setup mund të shfaqet në më shumë se një seksion. Gjendja e ruajtur nuk garanton
  që feed-i është i lidhur dhe nuk është sinjal hyrjeje; kur multi-agent është OFF, rekordet e tij nuk vlerësohen.
- `/setupet` — ID-të e setup-eve multi-agent të fundit, përfshirë ato vetëm në arkiv.
- `/anulo V6 XAUUSD` ose `/anulo V13 XAUUSD` — ndalon watch-et **e atij burimi dhe simboli**, jo vetëm
  një skenar. `V6` dhe `V13` janë të ndara. Komanda nuk prek pozicionet në MT5/cTrader. `clear_v13` ndalon
  ndjekjen V13 për simbolin, përfshirë një trade të hapur; ndjekja multi-agent e një trade-i tashmë të konfirmuar
  mund të vazhdojë. Kontrollo përgjigjen e botit për rezultatin.
- `/eksporto XAUUSD-123456789:A` — dërgon në pjesë tekstin e mesazheve të dorëzuara për **atë Setup ID**;
  zëvendëso shembullin me ID-në nga `/setupet` ose nga njoftimi. Mund t'i kopjosh dhe t'i dërgosh për analizë.
- `/ndihme` — përmbledhja e komandave.

Eksporti është një arkiv lokal i mesazheve multi-agent të dorëzuara që mbajnë Setup ID: nuk lexon historikun e
Telegram-it dhe nuk rikuperon mesazhe para instalimit. Regjistrimi i analizës tani përfshin ID-të; mesazhet pa ID,
mesazhet e padërguara dhe rrugët e tjera të njoftimit nuk përfshihen. Ruhen deri në 80 mesazhe për secilin nga
100 setup-et më të fundit; kur mbushet kufiri, më të vjetrat hiqen. Eksporti mund të jetë i paplotë, jo provë e
plotë e tregut apo e ekzekutimit real. Arkivi ruhet në `DATA_DIR/state.json` si tekst i zakonshëm, prandaj
mbro qasjen te skedari; për mbijetesë pas redeploy duhet storage/volume **persistent** në Railway.

Komandat pranohen vetëm kur `TELEGRAM_CHAT_ID` është ID numerike pozitive e një **chat-i privat** dhe ID e
përdoruesit dërgues përputhet me të; nuk pranohen nga grupe. Marrja e komandave përdor Telegram `getUpdates`:
mos përdor një webhook ose një proces tjetër polling për të njëjtin bot njëkohësisht. Komandat e vjetra në radhë
injorohen kur funksioni niset për herë të parë; pas kësaj ruhet offset-i. Botit i duhen `TELEGRAM_BOT_TOKEN` dhe
`TELEGRAM_CHAT_ID` dhe lidhje dalëse me Telegram. Eksportet ndahen vetëm me chat-in e autorizuar.

## Multi-Agent Confirmation (32 agjentë) mbi skenarët v6 dhe setup-et V13
`confirmation/` shton një konfirmim të dedikuar te cilësia mbi skenarët e `watch_v6` (`master-v6`) dhe setup-et e
`watch_v13` (`v13-zero-float-sniper`). **Nuk është bot trading-u:**
nuk hap, nuk ndryshon dhe nuk mbyll urdhra ose pozicione, nuk përdor MT5 / cTrader për execution (paketa nuk ka fare
kod brokeri; `test_confirmation.py` e kontrollon). Telegram është ura: ti lexon mesazhin (kryet tregon burimin, `V6`
ose `V13`) dhe, vetëm nëse vendos vetë, hyn manualisht në MT5 Mobile.
- **Si punon (zinxhir fabrike, një proces për punëtor):** pas `watch_v6` ose `watch_v13`, çdo setup kalon te Setup
  Intake Agent (burimet mbahen veç: `V13-` në ID, pra `clear_v13` nuk prek `v6` dhe anasjelltas). Çdo
  `CONFIRMATION_AGENT_INTERVAL_MS` serveri merr çmimin dhe qirinjtë M1 / M5 / H1 (H4 / D1 nga H1). Pastaj:
  - Zone Touch dhe Matematikani (Candle Mathematician) masin çdo qiri, refuzim, engulf, RR, TP dhe mbyllje: vetëm numra.
  - 10 punëtorët bazë e të jashtëm (një proces secili): Price Action, Market Structure, Liquidity, Momentum, Risk & RR,
    Invalidation, Session (ora), News (kalendari USD), Spread dhe Feed (freskia e të dhënave).
  - Bordi i 9 specialistëve: Candlestick Patterns (rreth 40 modele, strong / medium / weak), HTF (pse aty duhet të
    reagojë çmimi: FVG / block H1-H4, niveli i ditës së kaluar, swing H4), LTF (M15 / M5 / M1), Volatility,
    Manipulation Detector (stop hunt, kurth likuiditeti, stop run, inducement), False Confirmation, Historiani
    (sa larg dhe sa shpejt shkuan kthesat e ngjashme në historinë live M5 / H1 të simbolit) dhe **Institution
    Footprints** (gjurmët e institucionit: absorption, displacement, imbalance / FVG, stop run + rikthim, nivel i
    mbrojtur 3+ herë, retest i cekët i mbajtur, kompresim, failed auction — dhe kundër: distribution, displacement
    kundër). Kur feed-i ka **tick volume** (cTrader e jep gjithmonë), lexon edhe volumin: absorption kërkon bandë me
    volum jo të qetë, displacement mbi 2× volumin mesatar = pjesëmarrje reale, push me 0.7× = pa njeri pas, volum
    ekstrem + wick kundër = climax i refuzuar. Pa volum në feed e thotë hapur (`volumeAvailable: false`), nuk e shpik).
    Dhe **Magnets** (harta e magneteve: FVG-të e pambyllura M1 / M5 / H1, blloqet e pambyllura, swing-et M1 / M5, skajet
    e zonës — ndarë në *përpara* drejt targetit, ku ngec lëvizja, dhe *pas* çmimit, ku kthehet rikthimi normal; plus
    matja e push-it të fundit: sa përqind të tij u kthye, a mbajti, a u mbyll këmba e dytë me volum).
  - Agent Quality Controller (mbikëqyrësi) dhe Consensus (pesha: PA 22, Structure 20, Liquidity 20, Momentum 13,
    Risk 15, Session/News/Spread/Feed 5, Zone Touch 5).
  - Final Decision (përgjegjësi i punës, që i bashkon të gjitha) dhe Telegram Reporter.
  - Final Inspector (kontrollori pas prodhimit), dhe pas vendimit: Trade Health Manager, First 30 Min (30 minutat e para
    pas hyrjes), Stop Hunt (`hunter`, 60 min pas SL-së / zonës së thyer) dhe Accountant (llogaritari i librave).

  Agjentët janë rregulla deterministe (jo LLM), çdo pretendim me prova nga qirinjtë live. Te `SPEC` e secilit janë
  prompt-i, roli, inputet e lejuara, veprimet e ndaluara, rregullat e score-it dhe skema JSON e daljes.
- **Vendos vetëm Final Decision Agent.** ENTER NOW kërkon që kushtet më poshtë, përfshirë pranimin live,
  të mbeten të vlefshme për **60 sekonda** dhe të jetë mbyllur një M1 i ri pasi nis pritja. Nëse ndonjë kusht
  dështon ose ndërpriten vlerësimet/feed-i, pritja fillon nga e para. Pa çmim Bid/Ask, ATR M5 ose identitet të qirit M1, pritet; asnjë hyrje nuk
  nxirret nga vetëm pranimi. Kjo vlen për multi-agent V6 dhe V13, jo për rrugët e tjera të `watch_setup` / V13.
  V13 zero-float mund të humbasë hyrjen gjatë pritjes; rezultatet nuk janë vërtetuar me backtest.
  Pranimi: mid-i ka lëvizur në favor nga entry me `min(max(toleranca, 0.5 × ATR M5), 0.35 × risku)` dhe
  Bid (BUY) / Ask (SELL) ruan distancën `max(toleranca, min(0.25 × ATR, 0.2 × risku))` nga invalidimi.
  Risku matet nga entry te invalidimi; toleranca është 0.1 për XAUUSD, 0.02 për XAGUSD dhe 0.01% e mid-it
  (minimumi 0.00001) për simbolet e tjera. Kushtet e tjera janë:
  - score >= 75, ose >= 65 kur Price Action dhe Risk/RR mbështesin bashkë me Structure (ose me CHoCH të konfirmuar +
    Momentum / Liquidity), invalidimi është i pastër dhe konflikti LOW;
  - çdo kusht eksplicit i skenarit V6 (dritarja kohore, sweep/reclaim, MSS + displacement dhe kufiri i IFVG-së) duhet
    të provohet nga qirinjtë e mbyllur; FAIL i LTF-së është veto, jo votë që mund të anulohet nga score-i;
  - të paktën 2 nga 5 agjentët kryesorë pro, me Price Action dhe Risk/RR PASS; kundër trendit H4 kërkohet ose reclaim i
    likuiditetit / stop hunt në favor, ose CHoCH i konfirmuar me mbështetjen e Structure, Momentum ose LTF;
    **HTF FAIL + bias kundër + premium për BUY (ose discount për SELL) është veto e fortë**, jo vetëm një votë e butë
    e bordit, edhe kur ka CHoCH/reclaim lokal;
  - asnjë hard block, të dhëna të mira, konflikt jo HIGH, confidence >= 60 dhe asnjë rrezik i madh (p.sh. model i
    fortë i kundërt, kurth likuiditeti, konfirmim i rremë, M15 / M5 / M1 të gjitha kundër);
  - bordi i specialistëve jo kundër (më pak se 3 kundër, ose jo më shumë kundër se pro).
  - **konfirmimi duhet të jetë real (mësimi i 18.12.2026, BTCUSD SELL 12:00 NY: score 84, PA 100, Structure 100 dhe
    prapë i rremë):**
    - një reagim **chop nuk është hyrje** — sido që të dalë score-i; larg zonës (mbi 0.25R) edhe NEUTRAL lejohet vetëm
      si **pullback i kontrolluar** (qiri i fundit mbyll drejt zonës, jo duke shtypur ekstremin); impuls me setupin
      kalon gjithmonë. Fiket me `CONFIRMATION_NO_CHOP_ENTRY=false`;
    - **asnjë provë e madhe e konfirmimit të rremë** (qiri i shtytjes i fshirë, engulf kundër, M5 që mbyll përsëri
      brenda zonës): False Confirmation bëhet veto, jo pikë në score (`CONFIRMATION_NO_FALSE_PROOF`);
    - **asnjë obstakull HTF më i afërt se 0.6R para TP1** — nuk hyn drejt një muri (`CONFIRMATION_MIN_OBSTACLE_R`);
    - **RR i mbetur nga ky çmim:** hyrja bëhet direkt në MT5 me market, prandaj RR-ja matet nga Bid/Ask i tanishëm, jo
      nga çmimi i planit: duhen të paktën 1.5R deri te TP-ja e fundit (me spread-in), ndryshe hyrja ka ikur
      (`CONFIRMATION_MIN_LIVE_RR`);
    - **Historiani duhet të ketë avantazh** ndaj random walk (+5 pikë mbi 30+ kthesa të vendosura); 52% kundrejt 49%
      është short pa bazë dhe ENTER NOW nuk del (`CONFIRMATION_MIN_HIST_EDGE`, `CONFIRMATION_MIN_ANALOGS`);
    - **roja ditore bëhet portë:** pas 2 ENTER NOW të humbur në të njëjtën ditë (Tirana), hyrja tjetër kërkon score >=
      ENTER + 10 dhe konflikt LOW (`CONFIRMATION_COOL_DOWN_AFTER`, `CONFIRMATION_COOL_DOWN_SCORE`); shënimi
      ⚠️ ROJA DITORE mbetet në mesazhin e ENTER NOW;
    - **institucioni duhet të ketë lënë gjurmë** (`CONFIRMATION_MIN_FOOTPRINTS`, default 2): absorption (3+ M1 me
      lëvizje brenda një brezi të ngushtë, net ~0, wick-et kundër të ngrënë, dhe — kur ka tick volume — bandë që nuk
      tregtoi qetë), displacement (qiri me trup >= 75%
      dhe diapazon >= 1.5 ATR që mbyll përtej maksimumit/minimumit të fundit), imbalance/FVG e pambyllur, stop run +
      rikthim mbi pool, nivel i mbrojtur 3+ herë. Major = 2 pikë, minor (retest i cekët, kompresim, failed auction) = 1;
      distribution ose displacement kundër = −2. Pa gjurmë, ENTER NOW nuk del: *"nothing shows the institution is here"*.

  Pastaj Final Inspector e kontrollon produktin edhe një herë nga të dhënat e para: mesazhi i plotë (ticket-i ⚡
  MARKET ORDER, SL, TP, "Kontroll para se të hysh", score, arsyet ✅, rreziqet ⚠️, "MANUAL MT5 ENTRY ONLY"), vendimi në
  përputhje me çdo raport, çmimi live ende para TP1 dhe
  brenda 1R nga zona, të dhënat të freskëta. Një defekt e kthen ENTER NOW te Final Decision për riparim (WAIT me
  arsyen); pa defekt, mesazhi futet në kuti dhe dërgohet.

  Përndryshe vendimi është:
  - invalidim i fortë → INVALIDATED;
  - pasiguri ose të dhëna të pakta → WAIT;
  - çmimi > 1R larg zonës → jo ENTER NOW;
  - 2R larg ose TP1 i arritur → MISSED_MOVE.

  ENTER NOW dërgohet vetëm një herë për setup.
- **Mesazhet (me `· V6` ose `· V13` në krye):** 🟢 **REAL CONFIRMATION — ENTER NOW**, 🟡 WAIT, 🟠 AVOID,
  🔴 INVALIDATED, ⚪ MISSED MOVE / EXPIRED / CANCELLED. Sapo AI thërret
  `watch_v6` ose `watch_v13`, vjen 👁 AGJENTËT PO NDJEKIN TREGUN: simboli, burimi, ora kur u dërgua analiza, zonat, SL,
  TP dhe deri kur ndiqen. Pastaj dërgohen vetëm kur ndryshon diçka: prekja e zonës,
  gjendja, vendimi, invalidimi, skadimi, ENTER NOW i parë. Kur vjen analizë e re për të njëjtin simbol dhe burim,
  setup-et e vjetra në pritje anulohen pa njoftim dhe njoftimet e tyre ende në radhë hiqen; mesazhet e dërguara më parë
  në Telegram nuk fshihen. WAIT / AVOID kanë 60 s debounce, 10 min pushim dhe deri 8 për setup; prekja, ENTER NOW
  dhe mbyllja shkojnë gjithmonë.
- **🟢 REAL CONFIRMATION — ENTER NOW (ticket-i i parë, se hyrja bëhet direkt në MT5 Mobile):**
  1. `⚡ HYR TANI: SELL BTCUSD — MARKET ORDER` — drejtimi, simboli dhe lloji i urdhrit;
  2. `SL: 46465.00 (1R = 615.94)` — SL-ja dhe sa është 1R nga çmimi aktual (për volumin);
  3. `TP: TP1 44245.63 (2.6R) · TP2 43670.80 (3.5R) · TP3 42432.66 (5.6R)` — TP-të dhe sa R janë nga çmimi tani;
  4. `Çmimi tani: Bid … · Ask …` dhe `⏱ Konfirmimi: HH:MM NY` — çmimi në momentin e konfirmimit;
  5. `Mos hyr mbi X` (BUY) / `Mos hyr nën X` (SELL) — kufiri i chase-it 0.25R: po e kaloi, kjo hyrje ka ikur;
  6. `🐋 Shenjat e institucionit` — gjurmët që u gjetën, një për një (absorption, displacement, imbalance, stop run,
     nivel i mbrojtur…), me peshën totale;
  6b. `🧲` harta e magneteve — magnetet përpara targetit dhe `↩️ Rikthimi normal te` (niveli ku pritet rikthimi, që nuk
     është dështim), plus `⚡ Hyrje A` / `🔁 Hyrje B` dhe `🎯` targeti i profilit `hybrid`;
  7. `Kontroll para se të hysh` — udhëzimi i MT5, anulimi për spread/lajm, dhe **kur vdes ky konfirmim** (SL, INVALIDATED,
     ose ❌ KONFIRMIMI DOLI I RREMË brenda 30 min);
  8. pastaj setup-i, score-i, `Why confirmed` ✅, agjentët, matjet, rreziqet ⚠️ dhe `Final status: REAL CONFIRMATION —
     ENTER NOW · MANUAL MT5 ENTRY ONLY`.
  Pa këto rreshta mesazhi nuk dërgohet: Final Inspector e kthen ENTER NOW për rregullim.
- **Pas vendimit agjentët nuk ndalen (mesazhet shqip):**
  - **Pas ENTER NOW** ndjekin trade-in deri në 7 ditë: 📈 gjysma e rrugës drejt TP-së, ✅ TP1 (mbyll 1/2, SL në BE),
    🏆 TP2, 🛑 SL, ⚖️ BE. Trade Health Manager paralajmëron me prova: 🔴 RREZIK (strukturë e thyer, displacement
    kundër, fitimi po zhduket, M5 brenda / përtej zonës, para TP1) dhe ⚠️ KUJDES, 💚 kur trade-i shërohet. Kur fitimi
    arrin magnetin M5 që e ndaloi lëvizjen e shkuar (`AT_MAGNET`), këshilla është të marrësh një pjesë aty dhe SL në BE —
    pikërisht aty fitimi i vogël humbiste më parë. Në 30 minutat e para First 30 Min kontrollon nëse konfirmimi ishte i
    rremë (❌).
  - **Pas SL-së ose zonës së thyer** Stop Hunt (`hunter`) ndjek 60 min. Me rikthim të provuar (mbyllje M5 përsëri
    përtej nivelit + 2 prova të tjera) vjen ⚡ STOP HUNT I KAPUR dhe një setup i ri (`-SH`) që agjentët e gjykojnë nga
    zero. Pa prova vjen ⛔ KY SETUP NUK IA VLEN MË TË NDIQET.
  - **Pas MISSED MOVE** zona ndiqet për një rikthim (setup `-RT`).
  - **Pas AVOID / EXPIRED pa hyrje** ndjekin 24 orë dhe të thonë 📊 çfarë erdhi e para, TP1 apo SL.
  - **Drawdown-i real, me numra (MAE / MFE):** çdo trade i ndjekur ruhet me sa R shkoi kundër hyrjes (MAE) dhe sa R
    arriti më së miri (MFE); në mbyllje mesazhi shton `📉 Ky trade: MAE … MFE …`, dhe raporti mujor rreshtin
    `📉 Drawdown pas hyrjes: … mesatarisht (p90 …), MFE …`, të ndarë për **Hyrje A** dhe **Hyrje B**. Kështu pas 20–30
    rastesh e shih me numra nëse A/B ia vlen.
  - **Rroga e agjentëve dhe llogaritari:** Accountant shënon çdo përgjigje të tregut te llogaria e secilit agjent dhe
    mban librat ditorë e mujorë me orën e Tiranës (`Europe/Tirane`). `get_v6_status` / `get_v13_status` e tregojnë.
  - **Tabela e rezultateve (për testin e një muaji):** `get_v6_status`, `get_v13_status` dhe `/health` tregojnë:
    - sa ENTER NOW arritën TP1 para SL-së (win rate) dhe sa R dhanë trade-et e mbyllura;
    - për setup-et e prekura pa hyrje, sa do kishin fituar (të humbura) dhe sa do kishin humbur (të shmangura).
    Regjistri `confirmation.jsonl` rrotullohet pas 50 MB, që një muaj vendimesh të mbetet i plotë.
- **Pse deri tani mund të mos ketë ardhur asgjë:** multi-agent confirmation është e fikur si parazgjedhje (`CONFIRMATION_SYSTEM_ENABLED=false`). Gjithashtu, kjo nuk është detektor autonom që hap sinjale nga tregu: Gemini duhet të analizojë dhe të thërrasë `watch_v6` ose `watch_v13` që setup-i të regjistrohet; më pas sistemi pret prekjen e zonës, kalimin e kontrolleve dhe një vendim përpara mesazhit. `get_confirmation_status` dhe `/health` tregojnë nëse sistemi është ndezur, Telegram-i dhe cTrader-i janë gati, dhe sa setup-e po ndiqen. Nëse statusi thotë OFF, nuk do të ketë konfirmime.
- **Ndezja (Railway → Variables):** vendos `CONFIRMATION_SYSTEM_ENABLED=true` dhe `CONFIRMATION_MODE=live`, sigurohu që `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` dhe `CTRADER_*` janë plotësuar saktë, pastaj bëj **redeploy/restart** dhe verifiko `get_confirmation_status`. Këto janë ndryshime në Railway Dashboard; repo-ja nuk mund t'i aplikojë vetë. Pa ndezjen, v6 dhe V13 dërgojnë
  mesazhet e veta si më parë. Me `CONFIRMATION_MODE=live`, mesazhet e v6-ës dhe të setup-eve V13 që ndjek fabrika
  heshtin, sepse HYR TANI me një rregull të vetëm do ta anashkalonte vendimin e agjentëve (setup-et dhe trade-t e V13
  që ekzistonin para se t'i marrë fabrika vazhdojnë të njoftojnë normalisht). Me `simulation`, sistemi analizon njësoj,
  por mesazhet e tij shkojnë vetëm në log dhe v6 / V13 vazhdojnë si më parë.

  **Profili `hybrid` — dy mënyra hyrjeje (opsional, `CONFIRMATION_PROFILE=hybrid`).** Problemi që e lindi: çmimi
  shkonte pak në favor pas ENTER NOW, kthehej te origjina (swing M1, demand M5, FVG) dhe fitimi ikte; ose çmimi ikte
  direkt në TP dhe hyrja humbte. Prandaj harta e magneteve e ndan rrugën:
  - **Hyrje A (rruga e lirë):** asnjë magnet M5+ midis çmimit dhe TP1 → ENTER NOW menjëherë, si më parë. Mesazhi:
    `🧲 Rruga deri TP1 …: e lirë` + `⚡ Hyrje A`.
  - **Hyrje B (ka magnete):** boti pret që **rikthimi të konsumohet** (të paktën `CONFIRMATION_MIN_RETEST_PCT` e push-it
    të fundit — default 60% — dhe të mbajë: asnjë mbyllje M5 përtej zonës, pa low përtej SL-së) dhe pastaj **këmba e
    dytë** të mbyllë përtej rikthimit me volum ≥ `CONFIRMATION_MIN_RESUMPTION_VOL` (default 1.5× mesatarja M1). Vetëm
    atëherë ENTER NOW: `🔁 Hyrje B`. Pra drawdown-in e ha boti me durim, jo pozicioni yt.
  - **Target TP2** në këtë profil (TP1 merret me një pjesë), `CONFIRMATION_MIN_LIVE_RR` default 1.0 dhe
    `CONFIRMATION_MIN_FOOTPRINTS` default 1 — vetëm brenda `hybrid`; një vlerë e shkruar nga ti gjithmonë fiton.
  - Profili `zone` (parazgjedhja) **nuk ndryshon asnjë sjellje**: po ato porta, po ai mesazh. Kthimi prapa: variabla.
  - `CONFIRMATION_PROFILE=hybrid` i konfirmimit nuk lidhet me `hybrid.enabled` të botit të vjetër snajper në
    `config.yaml`: ky është vetëm emri i profilit të agjentëve.

  | Variabla | Parazgjedhja | Kuptimi |
  |---|---|---|
  | `CONFIRMATION_SYSTEM_ENABLED` | `false` | `true` e ndez |
  | `CONFIRMATION_MODE` | `live` | `live` = Telegram, `simulation` = vetëm log |
  | `CONFIRMATION_ENTER_SCORE` | `75` | score minimal për ENTER NOW; me konfluencë kritike mund të jetë 10 pikë më poshtë (50–100) |
  | `CONFIRMATION_WAIT_SCORE` | `60` | nën të, me 2+ agjentë kryesorë kundër: AVOID |
  | `CONFIRMATION_MIN_CONFIDENCE` | `60` | confidence minimale për ENTER NOW |
  | `CONFIRMATION_MIN_CORE_SUPPORTERS` | `2` | minimumi i weighted core votes pro (2–5); Price Action dhe Risk/RR përsëri kërkohen PASS |
  | `CONFIRMATION_MAX_CONFLICT_LEVEL` | `MEDIUM` | `LOW` ose `MEDIUM`; HIGH nuk lejon kurrë ENTER NOW |
  | `CONFIRMATION_NO_CHOP_ENTRY` | `true` | `false` fik vetoin e chop-it; reagimi duhet impuls ose pullback i kontrolluar |
  | `CONFIRMATION_NO_FALSE_PROOF` | `true` | `false` nuk e bllokon provën e madhe të konfirmimit të rremë |
  | `CONFIRMATION_MIN_OBSTACLE_R` | `0.6` | obstakulli më i afërt HTF para TP1 duhet të jetë të paktën kaq larg (0 = fikur) |
  | `CONFIRMATION_MIN_HIST_EDGE` | `0.05` | avantazhi minimal i Historianit mbi random walk (0 = fikur) |
  | `CONFIRMATION_MIN_ANALOGS` | `30` | kthesa të vendosura që duhen që Historiani të mund të vërë veto (8–1000) |
  | `CONFIRMATION_MIN_LIVE_RR` | `1.5` (`1.0` në `hybrid`) | RR i mbetur nga çmimi i tanishëm deri te TP-ja e fundit (0 = fikur) |
  | `CONFIRMATION_MIN_FOOTPRINTS` | `2` (`1` në `hybrid`) | pesha minimale e gjurmëve të institucionit (major 2, minor 1, kundër −2; 0 = fikur) |
  | `CONFIRMATION_PROFILE` | `zone` | `zone` = boti si është · `hybrid` = harta e magneteve, hyrje A / B, target TP2 |
  | `CONFIRMATION_MIN_RETEST_PCT` | `0.6` | sa e push-it të fundit duhet të kthehet që rikthimi të quhet i konsumuar (0–1) |
  | `CONFIRMATION_MIN_RESUMPTION_VOL` | `1.5` | volumi i këmbës së dytë kundrejt mesatares M1 (vetëm `hybrid`) |
  | `CONFIRMATION_COOL_DOWN_AFTER` | `2` | pas kaq ENTER NOW të humbur sot kërkohet score +10 dhe konflikt LOW (0 = fikur) |
  | `CONFIRMATION_COOL_DOWN_SCORE` | `10` | pikët shtesë që kërkon roja ditore (0–30) |
  | `CONFIRMATION_LIVE_ACCEPTANCE` | `true` | `false` çaktivizon vetëm portën e pranimit live |
  | `CONFIRMATION_REQUIRE_NEW_M1` | `true` | `false` heq kërkesën për një M1 të ri të mbyllur |
  | `CONFIRMATION_HOLD_MS` | `60000` | kohëzgjatja e kushteve të pandërprera (2000–600000 ms) |
  | `CONFIRMATION_AGENT_INTERVAL_MS` | `1000` | sa shpesh gjykojnë agjentët (250–60000) |
  | `CONFIRMATION_MAX_SETUP_AGE_MINUTES` | `240` | pas kaq minutash pa hyrje: EXPIRED (5–1440) |

  Përdor të njëjtat `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` dhe `CTRADER_*`. Nuk ka databazë (`DATABASE_URL` nuk
  përdoret): gjendja ruhet te `state.json`, çdo vendim te `DATA_DIR/confirmation.jsonl` (për kalibrim). Aty ruhen
  të plota edhe mesazhet e v6-ës dhe V13-ës që në `live` nuk shkojnë në Telegram (`v6_muted`, `v13_muted`), për t'i
  krahasuar me agjentët. Për t'i ndjekur setup-et 24 orë si v6: `CONFIRMATION_MAX_SETUP_AGE_MINUTES=1440`.
  `get_v6_status` dhe `get_v13_status` tregojnë edhe gjendjen e çdo setup-i dhe verdiktin e çdo agjenti; `/health` ka
  fushën `confirmation`.
- **Provë pa llogari:** `python test_confirmation.py`. `python -m confirmation.simulate` riluan 4 dhjetorin 2026 (me
  `--v13` riluan një setup V13 Zero Float) dhe
  shfaq mesazhet pa i dërguar: Skenari A del WAIT në prekje, pastaj ENTER NOW në 10:32 NY, 📈 në 10:40, ✅ TP1 në
  11:03 dhe 🏆 TP2 në 14:10; B del AVOID, pastaj EXPIRED dhe 📊 (SL 3792 u prek në 16:36, para TP1). Me
  `CONFIRMATION_MAX_SETUP_AGE_MINUTES=600` B invalidohet në 15:10 dhe në 15:15 vjen ⚡ stop hunt-i i kapur. Setup-et e
  tua i provon me `--csv`,
  `--setup '{"side": "LONG", ...}'` (ose `--v13 '{"side": "LONG", ...}'`), `--start HH:MM` dhe `--trend up|down|none`.
- **Kalibrimi:** çdo agjent kryesor jep pikë në shkallën e Final Decision Agent: 75+ = mbështet setup-in, 85+ =
  fort, 60 = neutral (p.sh. pa sweep). Kështu një setup që plotëson çdo kusht të ENTER NOW nuk bllokohet nga numri.

### Fabrika: punëtorët dhe Përgjegjësi

Konfirmimi punon si një fabrikë: 30 punëtorë, secili me një proces të vetëm dhe vetëm me të dhënat që i lejohen. Radha
është kjo:
1. Hyrja e setup-it dhe prekja e zonës.
2. Matematikani i qirinjve.
3. Dhjetë punëtorët bazë: price action, struktura, likuiditeti, momentumi, rreziku/RR, invalidimi, sesioni, lajmet,
   spread-i dhe të dhënat.
4. Bordi i specialistëve: modelet, HTF, LTF, volatiliteti, SMT, manipulimi, konfirmimi i rremë dhe historiani.
5. Kontrolli i cilësisë, konsensusi, vendimi final, inspektori final dhe raportuesi.

Pas vendimit vazhdojnë menaxheri i trade-it, roja e 30 minutave të para, gjahtari i stop hunt-it dhe llogaritari.

- **Faktet e përbashkëta**: punëtorët publikojnë atë që matin (pools e likuiditetit, nivelet HTF, ndërrimin e
  strukturës, divergjencën SMT, lajmet). Detektori i manipulimit i lexon këto fakte dhe shton prova: niveli HTF i
  fshirë +5, ndërrimi i strukturës pas fshirjes +5, SMT +10. Lajm brenda ±15 minutave nga fshirja: shënim dhe besim −10.
- **Kontrollet me radhë**: rreth çdo 5 minuta për çdo setup aktiv, Përgjegjësi kontrollon një punëtor me radhë.
  Shikon nëse jep të njëjtën përgjigje kur e rinis, nëse çmimet që përmend janë brenda qirinjve të vërtetë, dhe mat sërish
  prekjen e zonës dhe fshirjen e likuiditetit. Një defekt shkon si paralajmërim në fletën e punëtorit, pa Telegram.
- **Disiplina**: 3 ose më shumë paralajmërime në 7 ditë, ose saktësi nën 45% pas 30 rastesh, e çojnë punëtorin NË
  PROVË. Kur një vendim del gabim, "pse doli gabim" e quan shkakun PAKUJDESI nëse punëtori kishte defekte, dhe fajin e
  shkruan në fletën e tij.
- **Rregullimet në Railway**: `CONFIRMATION_SMT_PAIRS` (binjakët), `CONFIRMATION_BENCH` (punëtorët që pronari i heq
  nga vota), `CONFIRMATION_MONEY_PER_R` dhe `CONFIRMATION_MONTHLY_COSTS` (paratë te raporti i muajit).

### Raporti i muajit

Llogaritari mban librat sipas orës së Tiranës. Kur ndërrohet muaji, Telegram-i merr një herë raportin e muajit që
mbaroi: sa setupe u regjistruan dhe sa ENTER NOW u dërguan, sa fituan e sa humbën, fituesit e humbur dhe humbësit e
shmangur, R-të e tregtimeve të mbyllura dhe punëtorët më të saktë e më të dobët. Me `CONFIRMATION_MONEY_PER_R`
(paratë për 1R) raporti tregon edhe paratë, dhe me `CONFIRMATION_MONTHLY_COSTS` (kostot e muajit: AI, Railway) edhe
fitimin që mbetet. `/status` tregon raportin e muajit deri tani.

Roja ditore: kur sot (ora e Tiranës) kanë humbur 2 ose më shumë ENTER NOW, çdo ENTER NOW i ri del me shënimin
"⚠️ ROJA DITORE". Shënimi nuk e bllokon hyrjen; vendimi mbetet i pronarit.

### Punëtori SMT (tregjet binjake)

Gjatë vizitës në zonë, punëtori SMT krahason simbolin me binjakët e tij: arin me argjendin (XAGUSD) dhe me EURUSD-në,
BTC-në me ETH-në. Kur simboli bën një ekstrem të ri (fund më të ulët për BUY, majë më të lartë për SELL) që një binjak
nuk e bën, kjo është divergjencë SMT: një provë në favor të setup-it. Kur të gjithë binjakët e bëjnë të njëjtën gjë,
ai nuk jep mendim; një setup nuk e bllokon kurrë. Çiftet ndryshohen me `CONFIRMATION_SMT_PAIRS` (p.sh.
`XAUUSD:XAGUSD,XAUUSD:EURUSD,BTCUSD:ETHUSD`, që është edhe parazgjedhja; `off` e fik).

### Fleta e punëtorëve (Përgjegjësi)

Përgjegjësi mban për çdo punëtor një fletë: rastet, sa herë e kishte të drejtë dhe saktësinë. Pas 30 rasteve punëtori
fiton peshë nga 0.7 deri në 1.3 sipas saktësisë (75% e lart: 1.3). Nëse saktësia bie nën 45%, ai kalon NË PROVË:
gjysmë vote dhe gjysmë peshe, dhe në Telegram vjen një shënim. Nëse 30 raste më vonë është ende në provë, vjen një
propozim për ta hequr. Heqjen e vendos pronari: `CONFIRMATION_BENCH` në Railway (p.sh. `htf,ltf`) e nxjerr punëtorin nga
vota. Muret (zona, price action, RR, invalidimi, të dhënat, lajmet, spread-i) nuk hiqen kurrë. `/status` tregon
punëtorët që kanë peshë ose status tjetër.

### Përgjegjësi: linja dhe "pse doli gabim"

Nëse një punëtor ngec (rrëzohet) për 30 sekonda ose më shumë, Përgjegjësi dërgon një herë "⛔ LINJA U NDAL" me emrin
e punëtorit, dhe "✅ LINJA RINISI" kur punon sërish; ndërkohë asnjë ENTER NOW nuk del. Kur tregu e kundërshton vendimin
(ENTER NOW dhe SL-ja e para, ose pa hyrje dhe TP1 i pari), ai dërgon "🔍 PËRGJEGJËSI · pse doli gabim": kush e gaboi dhe
kush e kishte të drejtë, me fjalët e veta, dhe shkakun: MAKINË (rregullat) ose RRETHANË (lajme, spread, volatilitet,
ora). Ai mban edhe kostot e portave: për çdo rregull të ENTER NOW, sa setupe fituese e sa humbëse mbajti jashtë;
`/status` dhe raporti i muajit tregojnë se cila portë bllokon më shumë fitues (a është sistemi shumë i rreptë).

## Skill-i `v13-zero-float-sniper` (V13 Zero Float Sniper) dhe boti i tij
`skill/v13-zero-float-sniper` është V13 yt, me tekstin origjinal. Ndryshojnë vetëm tri vende: matrica e STEP 5 (Zero
Float → `watch_v13`), rreshti WATCH TOOL i output-it dhe STEP 8 (thirrja e `watch_v13` me numrat e bllokut, në vend
të "LIMIT manual"). V13 është vetëm Zero Float: Turtle Soup Deferred dhe momentumi shkojnë te `watch_v6`.
- **Instalimi:** në Claude ngarko `skill/v13-zero-float-sniper.zip` te Skills dhe zëvendëso `v13-zero-float-sniper` e
  vjetër.

**Boti (`watch_v13`, `clear_v13`, `get_v13_status`, vetëm te lidhja raw)** e kontrollon çmimin çdo 10 sekonda. Nuk
hap urdhra dhe nuk e ndryshon asnjë nivel. Parametrat: `symbol`, `side` (LONG / SHORT), `kurthi_extreme`,
`entry_zone_low`, `entry_zone_high`, `sl`, `tp1`–`tp3`, `invalidation`, `bsl_levels[]`, `ssl_levels[]`. Mesazhet në
Telegram:
- 📝 **Zero Float u regjistrua**, me zonën, kurthin, SL-në, TP-të, invalidimin dhe **PRE-CHECK**-un: BSL e papastruar
  mbi hyrjen e një SHORT-i (SSL nën hyrjen e një LONG-u) është aty ku shkon Stage 2 sweep, pra paralajmërim (V13
  PATCH 01). Paralajmërimi përsëritet te HYR TANI dhe te përgjigjja e tool-it për AI-në.
- 🟢 **ZONA U PREK → HYR TANI** në prekjen e parë të skajit të afërt të zonës (SHORT: `entry_zone_low`, LONG:
  `entry_zone_high`), aty ku mbushet LIMIT-i: mjafton wick-u i qiriut M1 që po formohet ose Bid-i live, pa pritur
  mbylljen. Mesazhi ka hyrjen, SL-në me pikët, TP-të me RR, PRE-CHECK-un, Bid/Ask-un, kufirin "mos hyr nëse çmimi ka
  kaluar hyrjen me 0.25R" dhe menaxhimin. Qiriu i minutës së regjistrimit nuk llogaritet (ka çmime nga para
  regjistrimit); në atë minutë vlen vetëm Bid-i live.
- ⚪ **ANULUA** kur zona nuk preket brenda 3 orëve.
- ⚠️ **STAGE 2 SWEEP** (një herë), kur pas hyrjes një wick kalon skajin e largët të zonës pa prekur SL-në: DD në R,
  cilat BSL / SSL u morën dhe nëse kurthi mbajti.
- ⛔ **INVALIDATION** kur një qiri M5 mbyllet përtej `invalidation`: mbyll trade-in, mos prit SL-në; me rezultatin në R.
- **Pas hyrjes**, mbi qirinjtë M1: ✅ **TP1** (mbyll 1/3, SL në BE), ✅ **TP2** (mbyll 1/3, SL te
  TP1), 🏆 **TP3**, 🛑 **SL**, ⚖️ **BE**, 🔒 **SL te TP1**; me dy TP, 1/2. Brenda një qiriu, ana e SL-së llogaritet e
  para. Trade-i ndiqet deri 7 ditë.
- **Setup i ri:** për të njëjtin simbol, zëvendëson atë që s'ka hyrë ende; një trade i hapur vazhdon të ndiqet.
  `clear_v13` i fshin të gjitha.

**Kujdes:**
- Një mbyllje M5 përtej invalidimit nuk vjen dot para prekjes: invalidimi është në skajin e largët të zonës ose
  përtej tij, pra çmimi e kalon zonën më parë. Prandaj ajo vepron pas hyrjes, si INVALIDATION.
- Serveri nuk i kontrollon vetë nivelet BSL / SSL: paralajmëron për ato që i jep AI-ja.
- "TP1 i konsumuar" (STEP 6) mbetet kontroll i AI-së para output-it: boti nuk e anulon setup-in kur çmimi arrin TP1
  para prekjes.
- Ky sistem nuk është matur me backtest.

Tool-et e të dhënave për çdo skill janë `get_prices` dhe `get_market_data` (çdo simbol, M1 deri MN1, deri 2000
qirinj për TF). `get_v11_data` mbetet vetëm për V11.

## Boti snajper XAUUSD — i ndalur
Boti është ndalur me `config.yaml`: `hybrid.enabled: false`, dhe `trading.enabled: false` si gjithmonë. Tani:
- nuk kërkon kandidatë dhe nuk zgjon Claude-in;
- nuk dërgon mesazhe në Telegram dhe nuk dërgon raportin e së hënës;
- tool-et e tij (`get_sniper_context`, `send_telegram`, `bot_status`) u hoqën nga lidhja raw;
  `get_v11_data` dhe `set_alarms` nuk e ndezin botin: punojnë vetëm kur i thërret AI-ja.

Kodi mbetet në repo, me gjithë historinë në git, nëse do t'i rikthehesh:
- `core/`, `strategy/`, `live/`, `backtest/`;
- dosjet e detyrave te `docs/`;
- raportet e backtest-eve te `report/out/`.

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
   | `NEWS_URL` | opsionale: kalendari i lajmeve te `get_v11_data` (ForexFactory si parazgjedhje); `off` = pa lajme |
   | `CONFIRMATION_*` | opsionale: Multi-Agent Confirmation (shih seksionin e tij); pa to është e fikur |
   | `CLAUDE_TASK_URL`, `CLAUDE_TASK_TOKEN` | nuk përdoren më: ishin për botin, që tani është i ndalur |

3. **Attach Volume** me mount path `/data`. Aty ruhet token-i i rinovuar: cTrader e ndryshon çdo ~30 ditë dhe
   serveri e rinovon vetë.
4. **Settings → Networking → Generate Domain**.

Linku për ILOS në Gemini: `https://<domain>/mcp/<MCP_SECRET>`. Për V11 në Claude dhe Gemini përdor
`https://<domain>/raw/<MCP_SECRET>`: jep vetëm çmimet dhe qirinjtë e çdo simboli të llogarisë IC Markets (ar,
kripto, forex, indekse si US30), pa LEVELS dhe pa tool-et e ILOS-it. Mos e ndaj: kushdo me të lexon çmimet (tregtim nuk bëhet
dot).

### 2b. Panel pa faqe variablash (p.sh. Wispbyte)
- Runtime **Python** (3.11 ose më i ri). Te Wispbyte, Startup e ka gati `main.py` dhe `requirements.txt`; kodi vjen
  nga **General → GitHub** (dega `claude/wizardly-keller-kal05c`).
- Variablat e tabelës më sipër shkruhen te **Configuration → Environment** (Wispbyte i ruan në `.env` pranë
  `main.py`, një për rresht: `EMRI=vlera`). Variablat e vërteta të mjedisit kanë përparësi. `.env` nuk shkon në git.
- Porti merret nga `PORT` ose `SERVER_PORT` (porti i panelit). `DATA_DIR` mund të mbetet bosh (`data/`).
- **HTTPS:** Wispbyte jep vetëm `IP:port`, kurse konektorët e Gemini-t dhe Claude-it duan `https://`. Me
  `NGROK_AUTHTOKEN` dhe `NGROK_DOMAIN` (llogari falas te ngrok.com dhe domain-i statik falas i saj) boti hap vetë një
  tunel; linku i konektorit bëhet `https://<NGROK_DOMAIN>/raw/<MCP_SECRET>`. Pa `NGROK_DOMAIN`, adresa ndryshon në çdo
  nisje dhe boti e dërgon në Telegram.
- Mos e mbaj njëkohësisht të ndezur edhe serverin e Railway-t: kur njëri rinovon token-in e cTrader-it, tjetri e
  humb lidhjen.

### 3. Gemini
Në **gemini.google.com** (në web): **Settings → Connectors → Connect to an MCP server** → ngjit linkun → **Next** →
**Connect**. Pastaj punon edhe në telefon. Google kërkon që **History/Activity** të jetë ON.

Kontroll i shpejtë i serverit: `https://<domain>/health`.

## Test
`pip install -r requirements.txt && python test_main.py && python test_core.py && python test_bot.py && python test_v11.py && python test_v6.py && python test_v13.py && python test_confirmation.py` (pa llogari cTrader).
`test_core.py` kontrollon përkufizimet me qirinj sintetikë dhe me qirinjtë realë XAUUSD të 01–02 dhjetorit te
`fixtures/`.
