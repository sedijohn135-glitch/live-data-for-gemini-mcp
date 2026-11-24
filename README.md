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

## Master skill: `ict-master` (folderi `skill/ict-master`)
Një skill i vetëm në vend të analyze-ict-xau-btc, GEM 1, GEM 2, ILOS, master-v6, V13 dhe V11. Në një run bën
hartën e likuiditetit (LPS), kurthin, collection gate-in dhe ekzekutimin, dhe kthen një fletë shqip: hyrje,
PRIT ose menaxhim. Mban vetëm chain-et që çmimi i arrin në këtë sesion (REACH, nga ADR, H1 dhe ora e mbetur e
kill zone-it). Zonat e largëta mbeten vetëm kontekst HTF.

## Alarmet (vetëm kur skill-i i kërkon: ict-master, GEM 1/2)
| Tool | Çfarë bën |
|---|---|
| `save_map` | Ruan hartën dhe monitoron çdo nivel të `htf_liquidity_alerts[]` dhe `alarms[]` |
| `get_map` | Merr hartën e fundit (pa copy-paste) + nivelet e prekura që atëherë + PRIT-in e fundit |
| `watch_wait` | Monitoron PRIT-in (mbyllje M15/M5/…), ANULOHET-in (M15) dhe afatin DËRGO |

Alarmet në Telegram (kërkojnë `TELEGRAM_BOT_TOKEN` dhe `TELEGRAM_CHAT_ID`):
- 🔔 kur çmimi prek një nivel të hartës (`CROSS_UP`/`CROSS_DOWN`, si alarmet e MT5, me çdo tik);
- ✅ PRIT u plotësua / ❌ ANULOHET / ⏰ afati: njëri prej tyre, ai që vjen i pari (H4 sipas blloqeve të MT5).

Rrjedha: `@ict-master XAUUSD` → 🔔 ose ✅/❌/⏰ në Telegram → `@ict-master XAUUSD rifresko`.
Harta e re zëvendëson të vjetrën dhe fshin PRIT-in e saj.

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
