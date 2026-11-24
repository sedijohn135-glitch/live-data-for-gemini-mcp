# ICT Live Data — çmime live për XAUUSD dhe BTCUSD

Ky server (në Railway) lexon çmimet e sakta nga llogaria jote IC Markets në cTrader dhe ia jep Gemini-t si
*connector* (MCP). E përdor çdo skill ose prompt analize. Nuk regjistron, nuk ruan dhe nuk dërgon asgjë: vetëm
jep çmime.

| Tool | Çfarë kthen |
|---|---|
| `get_prices` | Bid, Ask dhe spread tani për XAUUSD dhe BTCUSD, me orën UTC, Tiranë, New York dhe MT5 |
| `get_market_data` | Qirinjtë OHLC (Bid) të XAUUSD ose BTCUSD për D1, H4, H1, M15, M5, M1 + çmimi tani |

D1 dhe H4 ndjekin ditët me mbyllje në New York (D1 hapet 17:00 NY), pra janë të njëjtët qirinj si në grafikët
MT5 të IC Markets. Rreshti që mbaron me `*` është qiriu që po formohet ende.

## 1. cTrader Open API (një herë)
1. Hyr te <https://openapi.ctrader.com> me cTrader ID-në e IC Markets → **Applications → Add new app**.
   Prit derisa aplikacioni të aprovohet.
2. **Credentials** → kopjo **Client ID** dhe **Secret**.
3. **Playground** → scope **Account info** (vetëm lexim) → **Get token** → kopjo **Access token** dhe
   **Refresh token**.

## 2. Railway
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

3. **Attach Volume** me mount path `/data`. Aty ruhet token-i i rinovuar: cTrader e ndryshon çdo ~30 ditë dhe
   serveri e rinovon vetë.
4. **Settings → Networking → Generate Domain**.

Linku për Gemini: `https://<domain>/mcp/<MCP_SECRET>`. Mos e ndaj: kushdo me të lexon çmimet (tregtim nuk bëhet
dot).

## 3. Gemini
Në **gemini.google.com** (në web): **Settings → Connectors → Connect to an MCP server** → ngjit linkun → **Next** →
**Connect**. Pastaj punon edhe në telefon. Google kërkon që **History/Activity** të jetë ON.

## 4. Përdorimi
- Me skill: `@analyze-ict-xau-btc XAUUSD`. Skill-i merr vetë qirinjtë live; për rifreskim: `rifresko`.
- Me çdo prompt tjetër: `@ICT Live Data sa është ari tani?` ose
  `@ICT Live Data analizo BTCUSD në H1 dhe M15 sipas strategjisë sime ...`.
- Kontroll i shpejtë i serverit: `https://<domain>/health`.

## Test
`pip install -r requirements.txt && python test_main.py` (pa llogari cTrader).
