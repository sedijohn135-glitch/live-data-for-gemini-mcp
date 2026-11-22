# ICT Live Data — çmime live për Gemini + njoftim në Telegram

Ky server (në Railway) i jep Gemini-t çmimet live të llogarisë tënde IC Markets në cTrader, si *connector* (MCP).
Skill-i `analyze-ict-xau-btc` e bën analizën pa screenshot. Kur përgjigja është **PRIT**, Gemini e regjistron
setup-in, boti kontrollon mbylljet (PRIT në M15 ose M5 sipas zgjedhjes së skill-it, ANULOHET në M15) dhe të njofton në Telegram.

```
Ti: @analyze-ict-xau-btc XAUUSD ─▶ Gemini ─get_market_data─▶ Railway ─▶ cTrader (IC Markets)
Gemini: PRIT ─register_setup─▶ Railway kontrollon mbylljet M5/M15
Telegram: ✅ PRIT u aktivizua / ❌ ANULOHET / ⏰ afati DËRGO
Ti, te i njëjti chat: @analyze-ict-xau-btc XAUUSD rifresko ─▶ Gemini merr vetë M15/M5/M1 live ─▶ fletë e re
```

Gemini nuk mund të zgjohet nga jashtë, prandaj "rifresko" e shkruan ti. Screenshot nuk duhen më.

## 1. cTrader Open API (një herë)
1. Hyr te <https://openapi.ctrader.com> me cTrader ID-në e IC Markets → **Applications → Add new app**.
   Prit derisa aplikacioni të aprovohet (statusi bëhet aktiv).
2. **Credentials** → kopjo **Client ID** dhe **Secret**.
3. **Playground** → scope **Account info** (vetëm lexim, boti nuk tregton) → **Get token** → zgjidh llogaritë
   IC Markets → kopjo **Access token** dhe **Refresh token**.
   Nëse boti shkruan gabim lejeje për çmimet, merr token me scope **Trading**.

## 2. Telegram
1. Te **@BotFather**: `/newbot` → kopjo token-in.
2. Hap botin tënd dhe shtyp **Start** (pa këtë boti s'të shkruan dot).
3. Te **@userinfobot** merr **ID**-në tënde (numër).

## 3. Railway
1. **New Project → Deploy from GitHub repo** → `live-data-for-gemini-mcp`. Te **Settings → Source** zgjidh degën
   `claude/wizardly-keller-kal05c`.
2. **Variables**:

   | Variabla | Vlera |
   |---|---|
   | `CTRADER_CLIENT_ID` | Client ID |
   | `CTRADER_CLIENT_SECRET` | Secret |
   | `CTRADER_ACCESS_TOKEN` | Access token |
   | `CTRADER_REFRESH_TOKEN` | Refresh token |
   | `TELEGRAM_BOT_TOKEN` | token-i nga BotFather |
   | `TELEGRAM_CHAT_ID` | ID-ja nga userinfobot |
   | `DATA_DIR` | `/data` |
   | `CTRADER_ACCOUNT_ID` | opsionale: numri i llogarisë në cTrader; bosh = llogaria e parë **live** |

3. Kliko me të djathtën shërbimin → **Attach Volume** → mount path `/data`. Aty ruhen setup-et dhe token-i i
   rinovuar; pa volume humbasin pas çdo deploy.
4. **Settings → Networking → Generate Domain**, pastaj **Redeploy**.
5. Boti të shkruan në Telegram: **✅ Boti ICT Live Data u nis** + linkun për Gemini. Linku është sekret, mos e ndaj.

## 4. Gemini
1. Në **gemini.google.com** (në web, jo në app): **Settings → Connectors → Connect to an MCP server** → ngjit
   linkun nga Telegram ashtu siç është (pa `/` në fund) → **Next** → **Connect**. Pastaj punon edhe në telefon.
   Google kërkon që **History/Activity** të jetë ON.
2. **Skills**: hiq `analyze-ict-xau-btc` e vjetër dhe ngarko zip-in e ri (folderi `skill/analyze-ict-xau-btc`).

## 5. Përdorimi
- `@analyze-ict-xau-btc XAUUSD` (ose `BTCUSD`). Nëse Gemini kërkon screenshot, shto edhe `@ICT Live Data`.
- Setup → e vendos vetë urdhrin. **PRIT** → Gemini thërret `register_setup` (konfirmo kur pyet) → në Telegram
  vjen `📝 #N në pritje`.
- Kur vjen ✅ / ❌ / ⏰ → te i njëjti chat: `@analyze-ict-xau-btc XAUUSD rifresko`.
- Setup i ri për të njëjtin simbol zëvendëson të vjetrin. "anulo setup-in #N" → Gemini e heq.
- Kontroll i shpejtë: `https://<domain>/health`.

## Kufizime
- Boti ndjek vetëm mbylljet PRIT/ANULOHET dhe afatin DËRGO. Nuk vendos urdhra, nuk ndjek TP/SL.
- Google thotë se custom apps janë vetëm në anglisht. Nëse Gemini s'i përdor tools, shkruaj komandën në anglisht
  (`... XAUUSD refresh`); fleta del prapë shqip.
- Token-i i cTrader zgjat ~30 ditë dhe boti e rinovon vetë. Nëse rinovimi dështon (p.sh. e riautorizove app-in),
  vjen ⚠️ në Telegram: merr token të ri në Playground dhe ndrysho dy variablat e token-it.

## Test
`pip install -r requirements.txt && python test_main.py` (pa cTrader e pa Telegram).
