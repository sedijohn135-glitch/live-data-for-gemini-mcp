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

