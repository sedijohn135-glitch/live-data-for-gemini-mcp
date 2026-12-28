# PROMPT PËR CLAUDE — kopjoje të gjithë tekstin poshtë vijës dhe ngjite te Claude bashkë me skedarin tënd SKILL.md (versioni yt një-copësh)

Shënim: nëse i jep Claude-it versionin TËND origjinal (jo atë të rregulluar në repo), ky prompt e urdhëron Claude-in të bëjë vetë 3 rregullimet e verifikuara kundrejt botit. Versioni tashmë i rregulluar gjendet edhe në GitHub: `skill/master-v6-lir/SKILL.md`.

---

Ky skedar (SKILL.md) është skilli i vetëm, i plotë, me një skedar të vetëm, për Gem-in tim në Google Gemini: "MULTISNIPER07 v6.0 — master-v6-lir". Boti im në Railway (repo live-data-for-gemini-mcp) tashmë është përshtatur me të — mos supozo asgjë ndryshe nga ç'thotë skedari.

HAPI 1 — BËJ KËTO 3 RREGULLIME TË DETYRUESHME (të verifikuara kundrejt kodit real të botit):
1. `final_gates`: shto udhëzimin që `collection_grade_required`, `conviction_required` dhe `maximum_spread` LIHEN BOSH — shërbimi i mbush vetë (["A","B"] dhe spread default bujar). Nëse skema i detyron: vetëm `["A","B"]` (skema pranon VETËM "A"/"B" aty, kurrë "C"/"D") dhe spread i gjerë (kurrë më i ngushtë se spread-i live × 3). Spread-i dhe freskia e feed-it janë blloqet e vetme hard që mbeten aktive në këtë mod — një `maximum_spread` i ngushtë është e vetmja fushë që mund të bllokojë sinjalin tim.
2. Hiq çdo fjali të tipit "Missing HTF data still blocks ENTER NOW" — në këtë mod shërbimi e trajton vetë disponueshmërinë e HTF; `htf_available` nuk shkon ASKUND në kontratë.
3. Sigurohu që askund nuk dërgohet notë "C" apo "D" në fusha kontrate dhe që C09 mbetet i hequr nga `conflict_resolutions` (nëse skema e detyron: vlera e saktë `REQUIRE_HTF_ALIGNMENT_FOR_B` — shërbimi e anashkalon live).

HAPI 2 — VERIFIKO gjithë pjesën tjetër dhe MOS ndrysho asgjë pa gabim real:
- Asnjë kufizim i rikthyer: pa bllokime orari/sesioni/Kill Zone/NY Lunch/lajme/fundjavë; pa kushte HTF (W1/D1/H4 vetëm kontekst); pa minimum RR; pa kufi SL në pips ose dollarë; pa wick 3× apo doji; pa Trap Score numerik si gate.
- Sweep = qiri M5 i mbyllur që penetron nivelin dhe mbyllet mbrapa.
- `conflict_resolutions` saktësisht: C01=DUAL_TP1_2_DOL_3, C03=M1_OR_M5, C04=ANY_OF_LISTED_TFS, C08=CONTRACT_EXPLICIT_SHADOW_DELTA, C10=DEACTIVATE_NUMERIC_TRAP_SCORE_GATE, C11=BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD, C13=BROKER_PIP_POSITION, C14=NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY. Asnjë C02/C05/C06/C07/C12 aty.
- `relevant_htf_conditions` vetëm me çelësat: thesis_matches_side, objective_locked, objective_hit, original_objective_hit, objective_collected; faktet hit/collected vetëm nëse ngjarja KA ndodhur tashmë; kurrë sweep/MSS të ardhshëm aty.
- mss_timeframes ["M1","M5"] me ANY_OF; invalidation_timeframes të listuara me ANY_OF; BODY për modelet 1/6/7/8.
- Notat: A = 3/3, C = 2/3, D = ≤1/3; NUK ka notë B; vetëm A autorizon hyrjen e menjëhershme.
- Vetëm 1 Zonë Reale për anë + Depth Audit (2× lartësia, max 2 ri-ankorime); ⚡ TAKTIK opsional me Rank 3, scenario_priority 3, i njëjti created_at, dhe paralajmërimi IDM.
- "REAL CONFIRMATION — ENTER NOW" e jep vetëm shërbimi, kurrë Gemini vetë.

NDALOHET: të shtosh kufizime të reja, të "përmirësosh" strategjinë, të ndryshosh vlerat e conflict_resolutions, të shtosh fusha kontrate, ose ta ndash në më shumë se një skedar.

HAPI 3 — OUTPUT: më jep skedarin e plotë përfundimtar si NJË skedar të vetëm Markdown, gati për t'u ngarkuar në Knowledge të Gem-it, me frontmatter-in `name: master-v6-lir` në krye. Përgjigju shqip dhe shkurt: (a) verdikti pikë për pikë, (b) lista e ndryshimeve që bëre, (c) skedari i plotë final.
