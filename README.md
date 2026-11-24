# IC Markets Live Data — çmime live universale për XAUUSD dhe BTCUSD

Ky server (në Railway) lexon çmimet e sakta nga llogaria jote IC Markets në cTrader dhe ia jep Gemini-t si
*connector* (MCP). Është **universal**: e përdor çdo skill tregtimi ose çdo prompt, pa ndryshuar asgjë te skill-i.
Nuk regjistron, nuk ruan dhe nuk dërgon asgjë: vetëm jep çmime.

| Tool | Çfarë kthen |
|---|---|
| `get_prices` | Bid, Ask dhe spread tani për XAUUSD dhe BTCUSD, me orën UTC, Tiranë, New York dhe MT5 |
| `get_market_data` | Qirinjtë (Bid OHLC + volum tik-esh) të XAUUSD ose BTCUSD + çmimi tani |

`get_market_data`:
- **Timeframe-t:** MN1, W1, D1, H4, H1, M30, M15, M5, M1 (default: D1, H4, H1, M15, M5, M1).
- **Ora e qirinjve:** `new_york` (default), `mt5_server` (boshti kohor i grafikëve MT5), `utc`, `tirana`.
- **Qirinjtë:** janë të njëjtët si në grafikët MT5 të IC Markets. Dita hapet 17:00 New York, java të dielën 17:00
  New York. Qiriu i fundit i çdo timeframe është ai që po formohet, i shënuar me `*`.
- **Screenshot:** Gemini-t i thuhet të thërrasë këtë tool në vend që të kërkojë screenshot për këto dy simbole.

## Përdorimi në Gemini
- Me çdo skill: `@emri-i-skill-it @IC Markets Live Data XAUUSD`.
- Me çdo prompt: `@IC Markets Live Data sa është ari tani?` ose
  `@IC Markets Live Data analizo BTCUSD në W1, D1 dhe H4 sipas …`.
- Nëse Gemini kërkon prapë screenshot, shto në mesazh: "merr qirinjtë me get_market_data".

## Përjashtim: GEM 1 (mapper) + GEM 2 (executor)
Vetëm për këto dy skill-e (folderi `skill/gem-*`, secili me një shtojcë "LIVE DATA CONNECTOR ADDENDUM").
GEM 1 llogarit buxhetin e sesionit (`SESSION_REACH` = min(ADR e mbetur e ditës, H1 mesatar × orët deri në fund
të dritares London / NY AM / NY PM)). Vetëm zonat brenda tij bëhen CHAIN, alarme dhe TP; zonat që duan orë
të tjera ose ditë mbeten kontekst HTF.

| Tool | Kush e thërret | Çfarë bën |
|---|---|---|
| `save_map` | GEM 1 pas daljes | Ruan JSON-in dhe monitoron çdo nivel të `htf_liquidity_alerts[]` dhe `alarms[]` |
| `get_map` | GEM 2 në fillim | Merr JSON-in e fundit (pa copy-paste) + nivelet e prekura që atëherë + WAIT-in e fundit |
| `watch_order` | GEM 2 me çdo SNIPER SETUP | Ndjek urdhrin limit si brokeri: SELL mbushet me Bid dhe mbyllet me Ask, BUY anasjelltas. Refuzon urdhrin kur TP1 është më afër çmimit se hyrja (do të prekej para hyrjes) |
| `watch_wait` | GEM 2 kur del NO TRADE | Monitoron "body close ABOVE/BELOW X" në H4/H1/M15/M5/M1 (+ ANULOHET dhe afat, opsionale) |

Alarmet në Telegram (kërkojnë `TELEGRAM_BOT_TOKEN` dhe `TELEGRAM_CHAT_ID`):
- 🔔 kur çmimi prek një nivel të hartës (`CROSS_UP`/`CROSS_DOWN`, si alarmet e MT5, me çdo tik);
- 📌 urdhri sniper u regjistrua → ✅ limit-i u mbush, trade aktiv → 🎯 TP1, 🎯 TP2, 🏁 TP3 ose 🛑 SL;
- ❌ TP1 u prek para hyrjes ose ⏰ dritarja e sesionit mbaroi pa u mbushur: **anulo urdhrin**;
- ✅ kur mbyllet qiriu i WAIT-it (H4 sipas blloqeve të MT5); ❌ ANULOHET / ⏰ afati, kur janë dhënë.

Rrjedha: `@gem-1-mapper XAUUSD` → 🔔 → `@gem-2-execution XAUUSD` → 📌 → ✅ → 🎯/🏁/🛑
(ose ❌/⏰ → `@gem-2-execution XAUUSD`). Harta e re zëvendëson të vjetrën dhe fshin WAIT-in e saj. Një urdhër i ri
zëvendëson urdhrin e simbolit që s'është mbushur ende; trade-i aktiv vazhdon të ndiqet.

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
   | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | vetëm për alarmet e GEM: token-i nga @BotFather, ID-ja nga @userinfobot |
   | `CTRADER_ACCOUNT_ID` | opsionale: numri i llogarisë; bosh = llogaria e parë **live** |

3. **Attach Volume** me mount path `/data`. Aty ruhet token-i i rinovuar: cTrader e ndryshon çdo ~30 ditë dhe
   serveri e rinovon vetë.
4. **Settings → Networking → Generate Domain**.

Linku për Gemini: `https://<domain>/mcp/<MCP_SECRET>`. Mos e ndaj: kushdo me të lexon çmimet (tregtim nuk bëhet
dot).

### 3. Gemini
Në **gemini.google.com** (në web): **Settings → Connectors → Connect to an MCP server** → ngjit linkun → **Next** →
**Connect**. Pastaj punon edhe në telefon. Google kërkon që **History/Activity** të jetë ON.

Kontroll i shpejtë i serverit: `https://<domain>/health`.

## Test
`pip install -r requirements.txt && python test_main.py` (pa llogari cTrader).
