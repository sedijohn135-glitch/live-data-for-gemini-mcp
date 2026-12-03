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
