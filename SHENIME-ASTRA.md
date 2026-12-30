**Pjesa 1 — gjetja kryesore:** këtu ka disa rrugë vendimmarrjeje, jo një konfirmues të vetëm. `v6.py` vetëm ndjek skenarin; `v13.py` mund të sinjalizojë në prekjen e parë; `confirmation/` jep raporte dhe pikë; `zf_v6/` verifikon kontratën e strukturuar. Prandaj **“zona u prek”, “u konfirmua teknikisht”, “HYR TANI u dërgua” dhe “përdoruesi hyri” janë katër ngjarje të ndryshme**. Në skedarët e dhënë shoh marrje të dhënash nga cTrader dhe dërgim sinjalesh, jo vendosje urdhrash.

### Çfarë do të kontrolloja para live

1. **Koha e provës dhe koha e çmimit.** `engine.py` thërret modelin pa `session`, `quote_ts_ms` dhe `confirmation_ts_ms`; `shared_facts.py` i kalon të tria. Në rrugën e parë nuk bëhet krahasimi “tick pas konfirmimit”, ndërsa modelet Silver Bullet mund të refuzohen për mungesë sesioni edhe brenda orarit. Veç kësaj, `collection.py` mund ta njohë FVG-në vetëm te qiriri pasues, por të raportojë kohën e qiririt të mëparshëm. Testi kryesor: **asnjë hyrje me një çmim të ardhur para mbylljes që plotësoi provën e fundit**.
2. **LIR/MES: kontroll i hequr nuk do të thotë kontroll i kaluar.** `lir.py` shënon HTF si të disponueshëm dhe në favor, edhe kur nuk është matur; mund ta kthejë lajmin e bllokuar ose të padisponueshëm në `PASS`. Ruaj veç faktin real dhe vendimin e profilit: p.sh. `HTF=UNKNOWN`, `required=False`. Kjo ka rëndësi edhe për notën A/B dhe për raportet pas tregtimit.
3. **Mungesë të dhënash kundrejt `PASS`.** Në `confirmation/`, mungesa e kalendarit dhe e bazës së spread-it japin `PASS 100`; rregullat e deklaruara për unified janë të tjera. Gjithashtu, mungesa e Ask mund të trajtohet si spread zero. Duhet parë në pjesën 2 cili rezultat arrin realisht te Telegrami.
4. **Dërgimi i dyfishtë.** `outbox.py` lexon rreshtat `PENDING`, pastaj ua ndryshon gjendjen pa kusht që të jenë ende `PENDING`. Nëse punojnë dy dërgues, të dy mund të marrin të njëjtin sinjal. Çelësi unik mbron regjistrimin në DB, jo domosdoshmërisht dërgimin në Telegram.
5. **Dy gabime konkrete që mund të ndërpresin vlerësimin.** Në `hunter.py`, një prekje **fiks te SL** mund të japë `StopIteration`; në `orchestrator.py`, gjatë trajtimit të një gabimi të `zone_touch`, fushat `touched` dhe `touchQuality` kalohen dy herë dhe vetë trajtimi mund të japë `TypeError`.

### `confirmation/` — shënime për çdo skedar

Skedarët `agents/...` më poshtë janë brenda `confirmation/agents/`.

| Skedari | Çfarë bën / çfarë konfirmon | Çfarë bie në sy |
|---|---|---|
| `contract.py` | Standardizon raportet, statuset dhe nivelet BUY/SELL; përcakton ndjekjen pas vendimit. | `geo()` trajton çdo drejtim tjetër nga `BUY` si SELL. Duhet drejtim i validuar, zonë me gjerësi pozitive dhe risk pozitiv. |
| `config.py` | Lexon pragjet, mënyrën live/simulation dhe zgjedhjen legacy/unified. | Interpretimi i `OPERATING_MODE` përsëritet edhe te `zf_v6/config.py`; mirë të ketë vetëm një burim. |
| `orchestrator.py` | Filtron qirinjtë e mbyllur, pasqyron SELL dhe thërret zonën → agjentët → QC → konsensusin → finalin → inspektorin. | Përveç gabimit të mësipërm, pas vetos rigjeneron vendimin dhe mesazhin, por nuk riinspekton rezultatin e ri këtu. |
| `agents/zone_touch.py` | Klasifikon prekjen, thellësinë, vizitat, thyerjen M5 dhe TP1 të humbur. | Numëron edhe maksimumin e qiririt të prekjes për `MISSED_MOVE`. Nga OHLC nuk dihet nëse TP1 ndodhi **para** apo **pas** prekjes. |
| `agents/metrics.py` | Mat trupat, bishtat, engulfing, displacement, thellësinë, R dhe RR live. | Numërimet janë vetëm M1; disa përkufizime ndryshojnë nga `price_action.py`. `PASS 100` këtu do të thotë “u mat”, jo “hyrje e mirë”. |
| `agents/price_action.py` | Kërkon refuzim, rikthim përtej zonës, engulfing, displacement dhe mbyllje përtej nivelit IFVG. | Te M5 merr gjithë qiririn që përmban prekjen: bishti ose një pjesë e impulsit mund të ketë ndodhur më herët. |
| `agents/structure.py` | Kërkon CHoCH M1/M5, ekstrem të ri në favor, retest dhe përputhje me H4. | “Retest held” fiton pikë vetëm nga prekja e nivelit; nuk kërkon mbyllje që provon se niveli mbajti. |
| `agents/momentum.py` | Dallon impuls, tërheqje të kontrolluar, chop dhe spike kundër setup-it. | Kur historia para vizitës është e shkurtër, baza ATR merret nga seria aktuale dhe mund të përfshijë vetë reagimin që po matet. |
| `agents/risk.py` | Kontrollon hyrjen e vonuar, spread-in, distancën e SL dhe RR drejt TP-ve. | Pa Ask përdor spread zero; pa TP zbret vetëm 20 pikë, prandaj lokalisht mund të dalë `SUPPORT_ENTRY` edhe me RR të panjohur. |
| `agents/invalidation.py` | Invalidon me mbyllje M5/M15 përtej nivelit eksplicit; prekje SL para hyrjes jep `WAIT`, jo invalidim të tezës. | Skadenca vendos gjithashtu `invalidated=True`. Konsensusi e lexon si invalidim; vendimi final duhet të ruajë dallimin `EXPIRED`. |
| `agents/false_confirm.py` | Bllokon shtytjen e rreme: impuls i fshirë, engulfing kundër, kthim në zonë dhe prova ndihmëse. | I njëjti qiri mund të fshijë impulsin dhe ta përpijë atë; pikët nuk janë domosdoshmërisht dy prova të pavarura. |
| `agents/historian.py` | Mat sa shpesh analogët historikë arrijnë TP1 para SL, kohën tipike dhe orët aktive. | Rastet pa rezultat përjashtohen nga hit-rate; matja e lëvizjes ndalet te TP/SL. Pra nuk është probabilitet për çdo setup, as maksimumi i gjithë lëvizjes. |
| `agents/volatility.py` | Mat ATR M5, SL ndaj zhurmës, shtypjen/zgjerimin dhe hapësirën ditore sipas ADR. | `tp1InAdrLeft` del `True` sa herë dita ka përdorur më pak se 80% të ADR, edhe nëse TP1 është më larg se hapësira e mbetur. |
| `agents/intermarket.py` | Kërkon SMT: simboli merr ekstremin e orës së kaluar, ndërsa një treg partner jo. | Mjafton nga një qiri në secilën dritare. Seri të paplota ose jo të sinkronizuara mund të duken si divergjencë. |
| `agents/ltf.py` | Kontrollon përputhjen M1/M5/M15 nga struktura dhe lëvizja neto. | Ndërton M15 nga M5 pa verifikuar që grupi ka të tre qirinjtë. |
| `agents/session.py` | Emërton sesionin NY dhe penalizon rollover, mbylljen e së premtes e hapjen javore. | Nuk merr simbol si input: e njëjta penalizim zbatohet edhe për BTC. Është kontekst, jo provë likuiditeti. |
| `agents/news.py` | Bllokon lajmet ±30 min; paralajmëron 30–90 min përpara. | Pa kalendar jep `PASS 100`. Supozon gjithashtu se lista hyrëse është filtruar paraprakisht për USD me impakt të lartë. |
| `agents/spread.py` | Paralajmëron në ≥2.5× bazën dhe bllokon në ≥4×. | Pa kuotë ose bazë jep `PASS 100` me flamur “nuk u gjykua”. |
| `agents/feed.py` | Bllokon nëse mungon M1 ose qiriri i fundit është më i vjetër se 3 min. | Nuk provon freskinë e Bid/Ask; për këtë duhet kontrolli i tick-ut, jo vetëm i qiririt. |
| `agents/quality.py` | Kontrollon skemën, provat, mungesat dhe katër kontradikta të përcaktuara. | `avail.get(k, True)` trajton si të disponueshëm një input që mungon nga harta e disponueshmërisë. |
| `agents/consensus.py` | Peshon agjentët kryesorë, besueshmërinë dhe konfliktet; bashkon sesion/lajme/spread/feed. | Mund të japë `PASS` vetëm sepse konflikti është `LOW`, edhe kur pikët janë të ulëta. Nuk është autorizim hyrjeje. |
| `agents/first30.py` | Pas hyrjes kërkon kthim në zonë plus engulfing ose displacement M5 kundër. | Mund të bashkojë dy ngjarje nga qirinj të ndryshëm; pa asnjë M5 pas hyrjes prapë thotë se konfirmimi “mban”. |
| `agents/hunter.py` | Pas SL/invalidimit kërkon reclaim M5 + dy prova për një kandidat të ri `-SH`. | Përveç rastit `low == SL`, seria nuk pritet te `hunt['until']`; në një vlerësim të vonuar mund të pranojë prova pas afatit. |

### `zf_v6/` — kontrata e strukturuar dhe sinjali

| Skedari | Çfarë bën / çfarë konfirmon | Çfarë bie në sy |
|---|---|---|
| `engine.py` | Regjistron kontrata të versionuara; vlerëson 30 kontrolle dhe ndan setup-in valid, konfirmimin teknik dhe çmimin e vlefshëm. | Rruga direkte ndryshon nga `shared_facts.py` si te koha e kuotës, ashtu edhe te HTF: përdor bias-in e deklaruar në kontratë. |
| `shared_facts.py` | Ndërton një pamje të përbashkët të feed-it, HTF, objektivit, trap-it, PDA, modelit dhe RR. | Te trap-i kalon `sweep.confirmed` edhe si `rejection_confirmed`. Nëse kontrata nuk kërkon close-back, refuzimi mund të raportohet pa ndodhur. |
| `collection.py` | Verifikon **sweep → displacement/FVG → MSS**, me timeframe, Shadow Delta dhe notë A–D. | Koha e konfirmimit duhet të përfshijë edhe qiririn që përfundon FVG-në, jo vetëm qiririn e displacement-it. |
| `models.py` | Regjistër me 22 modele: 10 të implementuara, 2 vetëm filtra, 10 që kërkojnë sqarim. Kontrollon trigger-in dhe çmimin brenda zonës së autorizuar. | Modeli #5 përshkruan rejection **plus shift**, por dega e modelit nuk kërkon `shift_ok`; sot mund ta mbulojë një kontroll tjetër, jo vetë modeli. |
| `structure.py` | Mat ATR para qiririt, swing të konfirmuar, displacement, MSS/CHoCH dhe CISD. | Referenca eksplicite shënohet “e përdorur” edhe nga një thyerje para sweep-it. Kjo mund të fshehë thyerjen e vlefshme pas tij. |
| `fvg.py` | Zbulon FVG me trupa ose bishta; ndjek mitigim, inversion dhe reclaim të FVG-ve kundërshtare. | Një FVG e importuar si `INVERTED` nuk merr kohën e inversionit nga kontrata; `max()` mund të mbetet pa vlera. |
| `pda.py` | Kontrollon zonën PDA, numrin e prekjeve, përparësinë e breaker-it dhe lidhjen me objektivin. | Numëron **qirinj**, jo **vizita**: tre qirinj rresht në të njëjtën vizitë mund ta shpallin zonën të konsumuar. |
| `trap.py` | Verifikon ngjarjet e likuiditetit, kushtet e trap-it dhe përjashton qirinjtë mashtrues. | Shumë fakte marrin të njëjtën kohë `latest_liq_ts`, edhe displacement dhe shift; një `SEQUENCE` kështu nuk provon rendin real. |
| `trap_rubric.py` | Jep notë eksperimentale 0–9, të ndarë nga nota e Gemini-t. | Te thirrësi, Shadow Delta `NOT_APPLICABLE` mund të marrë pikën “bisht ≥3×”. “Nuk kërkohet” nuk është “u mat”. |
| `risk.py` | Llogarit me `Decimal` çmimin Ask/Bid, spread, SL dhe RR pa rrumbullakim për autorizim. | Kur kërkohet SL përtej sweep-it, por `sweep_extreme=None`, ai kontroll kapërcehet; funksioni nuk duhet ta quajë vetë SL-në të provuar. |
| `htf_facts.py` | Ndan HTF në “me setup-in”, “kundër” dhe “i panjohur”. | `aggregate_alignment()` heq H1 me `del h1`. H1 raportohet, por nuk vendos rezultatin e përbashkët. |
| `conditions.py` | Vlerëson kushtet e kontratës: `FACT`, `ALL_OF`, `ANY_OF`, `NOT`, `IF_THEN`, `SEQUENCE`. | `ALL_OF` me të gjitha degët `NOT_APPLICABLE` jep `PASS`; `SEQUENCE` lejon kohë të barabarta. Duhet semantikë e qartë për provat e detyrueshme. |
| `conflicts.py` | Regjistron 14 paqartësi strategjie dhe ndan zgjidhjet e lejuara live nga supozimet paper. | `resolve_conflict()` verifikon që zgjedhja njihet, jo që është aprovuar live. Filtrimi live bëhet veçmas. |
| `standard_profile.py` | Jep profilin standard: range ≥1 ATR14, trup ≥60%, FVG ≥1 tick; BODY për #1/#6/#7/#8. | `verify_supported_feed_ticks()` krahason vlera lokale default; nuk është verifikim me kuota reale të IC Markets. |
| `policy.py` | Hartë e roleve dhe e kontrolleve: të detyrueshme, sipas modelit ose këshilluese. | Është deklaratë politike, jo provë që kontrolli ekzekutohet. Veçanërisht për lajmet, spread-in dhe vonesën M1 duhet parë zbatimi unified. |
| `config.py` | Zgjedh legacy/shadow/paper/live dhe kontrollon gatishmërinë. | `load_config()` reagon vetëm ndaj mungesës së aprovimeve të politikës; për tick-size duhet provuar që gatishmëria rikontrollohet me specifikimet reale para sinjalit. |
| `mode_store.py` | Ruan `/vjeter`, `/lir`, `/mes` në `mode.json`; MES përfshin LIR. | Ky është profil strategjie, jo çelësi paper/live. Të dyja duhen treguar në diagnostikë. |
| `lir.py` | Zbaton përjashtimet LIR dhe formaton sinjalin shqip. | Ka shumë funksione leximi për parametra individualë. Më me rëndësi: `minimum_rr=0` vetëm nuk çaktivizon degën dual-target te `risk.py`; duhen kontrolluar rregullat efektive. |
| `market_feed.py` | Përkufizon Tick/Bar, sesionet dhe kontrollet e lidhjes, kuotës, rendit e boshllëqeve. | Vjetërsinë e qiririt të fundit e kontrollon vetëm për M1. M5 i ngrirë mund të kalojë kur M1 vazhdon normalisht. |
| `event_stream.py` | Radhë eventesh, cache qirinjsh, deduplikim, spread median dhe latencë. | Kur humbet një `BAR_CLOSE` nga mbushja e radhës, nuk shton simbolin te `overflow_symbols`, ndryshe nga tick-u. Risinkronizimi mund të mos kërkohet për simbolin e duhur. |
| `decimal_utils.py` | Validon numra të fundëm, tick-grid, pip dhe formatim çmimesh. | Bazë e mirë për një llogaritje të vetme; mos rikthe vlerat e formatuara në llogaritje tregtimi. |
| `db.py` | Ruan setup-e, prova, sinjale, outbox dhe autorizime. Rruga consolidated i ruan sinjalin, autorizimin dhe mesazhin në një transaksion. | Kjo pjesë ia vlen të ruhet. Për dërgimin mungon këtu një përditësim i kushtëzuar që rezervon mesazhin për vetëm një punëtor. |
| `outbox.py` | Rikontrollon kuotën, zonën dhe sigurinë para Telegramit; pa ACK nuk riprovon verbërisht. | Për rreshtat LIR të modeleve të zonës ka përjashtim nga kontrolli standard i origjinës; kërkohet ende rivlerësim. Duhet test më vete për këtë rrugë. |
| `registration_ack.py` | Njofton regjistrimin një herë për ID/version dhe thotë shprehimisht se hyrja nuk është lejuar. | Ndarje e mirë: **regjistrim ≠ konfirmim teknik**. |
| `lifecycle_notify.py` | Njofton prekjen, pritjen për çmim, hyrjen e humbur, invalidimin, skadencën ose nevojën për analizë të re. | “Mos hyr nën zonë” nuk është formulim simetrik për SELL; më saktë “mos hyr jashtë intervalit të autorizuar”. |
| `post_signal.py` | Ndan sinjalin e dërguar, simulimin dhe hyrjen/daljen e konfirmuar nga përdoruesi. | `_make_conf_setup()` mund të thërrasë `float(None)` kur `zone_low`, `zone_high` ose `invalidation_level` janë ruajtur si `null`. |
| `shadow.py` | Krahason legacy me unified pa autorizuar hyrje; nuk shpik fusha për kontratat e paplota. | `EARLIER` përdoret edhe kur legacy nuk ka dhënë fare hyrje; kjo nuk është ende vonesë e matur. |
| `eval_diag.py` | Regjistron kontrollet, arsyet e pritjes dhe vendimin e fundit. | `failed_gates` përmban edhe `NOT_APPLICABLE`; Bid/Ask në firmën e logut mund të prodhojnë log në çdo ndryshim çmimi. |
| `storage_cleanup.py` | Mban raportet e fundit, pastron dy tabela diagnostike dhe mat hapësirën. | Faqet e lira brenda SQLite nuk janë hapësirë e lirë për Telegram/log/WAL; alarmi i diskut duhet të shohë edhe hapësirën reale të filesystem-it. |

### Feed, strategji dhe rrugë të vjetra

| Skedari | Roli dhe vërejtja kryesore |
|---|---|
| `ctrader.py` | Merr Bid/Ask dhe qirinj, rilidhet dhe rifreskon token-in. Pas rilidhjes pastron kuotat, por jo `live_bars`; një qiri nga lidhja e vjetër mund të raportohet si sapo i mbyllur. Pa llogari të zgjedhur merr të parën live, jo domosdoshmërisht atë të synuar. |
| `broker_precision.py` | Verifikon tick-size me metadata dhe diferencat e të paktën katër çmimeve të ndryshme. Supozon `tick_size == 10^-digits`; kjo nuk vlen për çdo instrument. |
| `core/__init__.py` | ATR, swing, strukturë, FVG, agregim dhe statistika Zero Float. FVG këtu është me **wick**, ndërsa V11 përdor **body**; gjithashtu disa matje të mbushjes përdorin edhe qiririn në formim. |
| `v11/__init__.py` | Ndërton analizën ICT, modelet, kushtet që mungojnë dhe alarmet. Kushti i quajtur “D1 and H4” lejon H4 **kundër**, për sa kohë nuk është `UNCLEAR`. `advance()` mund të plotësojë disa kushte çmimi nga i njëjti M1 pa ditur rendin brenda tij. |
| `v6.py` | Watch legacy: prekje, invalidim M5/M15, TP1 hipotetik dhe skadencë; **nuk autorizon hyrje**. `_mss_displacement()` duket i papërdorur dhe referon `swings`/`displacement` pa importe. |
| `v13.py` | Hap ndjekje hipotetike në prekjen e parë dhe prodhon tekst `HYR TANI`; pastaj ndjek sweep, TP/SL dhe invalidim. Çmimi i regjistruar është skaji i zonës, jo domosdoshmërisht Ask/Bid i arritshëm kur mbërrin alarmi. |
| `old.py` | Pasqyrim SELL, swing, menaxhim hipotetik TP/SL dhe dërgim legacy. `flush()` mund të dërgojë sinjal të vonuar vetëm me paralajmërim, pa riverifikuar çmimin si outbox-i unified. |
| `strategy/__init__.py` | Gjeneron vetë kandidatë sweep → CHoCH → displacement → FVG dhe variante First Presented. Te `first_presented()` mjafton çdo pool i marrë së fundmi; nuk verifikohet ana SSL/BSL për drejtimin përkatës. |
| `live/__init__.py` | Rrugë hybrid më vete: krijon kandidatë, i dërgon te **Claude**, simulon rezultatet dhe përgatit raport javor. Nuk është marrësi i kontratës Gemini. Rrumbullakon me 2 shifra dhe `text[:limit]` mund të presë JSON në mes. |
| `backtest/engine.py` | Simulon mbushje, SL/TP, kosto dhe kufi ditor. Nuk provon rezultat live: përdor spread të konfiguruar e supozime brenda M1; pozicionet ende të hapura në fund të të dhënave nuk hyjnë në numërimin ditor. |
| `telegram_commands.py` | Kufizon komandat te pronari në chat privat; jep diagnostikë, eksport, anulim dhe ndryshim profili. Teksti i LIR përmend A/B, ndërsa MES i referohet LIR si A–F: operatori duhet të shohë listën reale të modeleve aktive. |

**Çfarë duket e tepërt:** `pass` në fillim të skedarëve e funksioneve nuk bën asgjë. Por dublikimi me kosto reale është tjetër: **RR, prekja, FVG, oraret dhe invalidimi llogariten në disa vende me kuptime të ndryshme**. Nuk do t’i hiqja ende modulet legacy; së pari do të verifikoja në pjesën 2 rrugën konkrete **kontratë Gemini → autoriteti aktiv → prova e fundit → kuota e parë e vlefshme → një mesazh Telegram**. Kjo ndan kodin që ndikon te sinjali nga ai që shërben vetëm për krahasim.