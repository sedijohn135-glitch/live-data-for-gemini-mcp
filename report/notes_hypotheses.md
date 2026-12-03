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
