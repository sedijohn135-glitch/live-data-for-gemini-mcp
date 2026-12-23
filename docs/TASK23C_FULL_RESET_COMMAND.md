# Task 23C — Fshirja e plotë me komandë nga Telegram (`/fshije`)

Operator-authorized FULL reset of every setup and monitoring record, delivered as a **private Telegram
command** instead of a console procedure. This document describes what the command does, why it is
safer than deleting database files from a shell, and exactly what it refuses to touch.

Status of this document: the code below is implemented and covered by `test_full_reset_command.py`.
**It has not been executed against production.** Nothing here asserts that any production database was
reset — only the operator's runtime output can prove that.

## 1. Pse brenda procesit e jo nga Console

The production service is a **single process** (`railway.json` → `startCommand: "python main.py"`). That
one process owns:

- the only SQLite connection, `ZFDatabase.conn` (`zf_v6/db.py:21`, created once and cached in
  `_ZF_RUNTIME["db"]`, `main.py:_get_zf`);
- every background writer: `zf_v6_event_loop`, `zf_v6_dispatch_worker`, `watch()`, `confirmation.run()`
  and the Telegram poller — all `asyncio` tasks created in `main()`.

A shell procedure therefore has to *stop the deployment* before it may touch any file, and Railway's
Console may not be available once the deployment is stopped. The Telegram command sidesteps that
entirely: **the reset runs inside the sole writer process**, on the connection the application already
holds, so no database file is ever unlinked or replaced under an active writer, and no deployment has
to be stopped.

The command handler is deliberately **synchronous** (`main._run_full_reset` is a plain `def`, called
directly from the poller). The event loop cannot interleave another task's write into the middle of
the reset. The cost is that the bot pauses for the duration of the delete + `VACUUM` — measured
locally at well under a second for a ~92 MiB database.

## 2. Komandat

| komanda | çfarë bën |
|---|---|
| `/fshije` | **Parapamje, vetëm lexim.** Shfaq numërimin real të rreshtave në SQLite dhe të të dhënave të vjetra në `state.json`, plus hapësirën e lirë në `/data`. Nuk fshin asgjë. Armon dritaren e konfirmimit. |
| `/fshije PO` | **Kryen fshirjen.** Pranohet vetëm nëse `/fshije` është dërguar brenda 2 minutave të fundit. |

Anything else (`/fshije jo`, `/fshije PO diçka`) is rejected with a usage line. A `PO` without a fresh
preview, or with an expired window, refuses and deletes nothing.

Authorization is the existing one (`telegram_commands.authorized`): only the configured **private** chat
whose id equals `TELEGRAM_CHAT_ID`, from a non-bot sender whose id is the same chat. A group chat,
another user, a bot sender or a malformed chat id gets no reply and triggers nothing.

## 3. Çfarë fshin

**SQLite (`zf_v6/full_reset.py:reset_database`)** — on the existing connection, inside one
`BEGIN IMMEDIATE … COMMIT` transaction:

```
zf_agent_reports, zf_events, zf_outbox, zf_signals,   (children of zf_setups)
zf_setups,                                             (parent — deleted last of this group)
zf_legacy_watches, zf_event_log, zf_post_signal, zf_replay_runs, zf_shadow_comparisons
```

The order is not cosmetic: `zf_agent_reports`, `zf_events`, `zf_outbox` and `zf_signals` carry foreign
keys onto `zf_setups` and the connection runs with `PRAGMA foreign_keys=ON`, so the children must go
first. Verified against the real schema, not assumed.

`DELETE` alone returns **zero bytes** to the filesystem (measured in Task 23A: file size byte-identical,
pages only moved to the freelist). The reset therefore follows with `PRAGMA wal_checkpoint(TRUNCATE)` →
`VACUUM` → `PRAGMA wal_checkpoint(TRUNCATE)` so the space is actually returned. A `VACUUM` failure is
reported in the reply but does not undo the reset that already committed.

**`state.json` (`reset_legacy_state`)** — emptied **in place**, never replaced:

| çelësi | çfarë pastrohet |
|---|---|
| `setups` | planet aktive ILOS |
| `journal` | historiku i planeve / hyrjeve / NO TRADE |
| `v6` | `watches` + `sent` (çelësat e dedup-it të njoftimeve) |
| `v13` | `setups` + `outbox` |
| `confirm` | `records`, `outbox`, `ledger`, `score`, `daily`, `monthly`, `files`, `unifiedCorrelationIds`, `mm` |
| `v11_alarms` | planet e alarmeve të V11 |
| `hybrid` | `seen` / `fires` / `sweeps` / `open` |
| `spreads` | statistika e spread-it sipas orës |
| `last_report`, `hybrid_report`, `telegram_archive` | hiqen fare |

**Why "in place" is a hard requirement, not a style choice.** `confirmation.run()` takes
`box = ensure_state(deps.state)` once and keeps that reference for the whole life of the task, and
passes the same object to `send_loop` (`confirmation/__init__.py:421,428`). `confirmation/state.py`
says so explicitly: *"repaired in place: the live loop, the sender and the MCP tools all hold this same
dict, so it is never replaced."* If the reset assigned a **new** dict to `state["confirm"]`, the running
loop would keep the old object and **its queued outbox would still be delivered to Telegram**. The
reset therefore clears the existing dict and list objects and asserts identity is preserved
(`test_confirmed_reset_clears_everything_safely` checks `id(live_box) == id(main.state["confirm"])`).

**Regjistrat JSONL (`remove_runtime_logs`)** — `confirmation.jsonl`, `hybrid.jsonl` and their `.1`
rotations. Both logs are append-only and recreate their file *and* parent directory on demand
(`Journal.write` → `mkdir(parents=True, exist_ok=True)`, `live.record` → same), so deleting them needs no
replacement structure.

Finally the pending Unified event queue is drained in place (`OrderedEventQueue.drain_all`) and
`state.json` is written atomically through the existing `save()` (temp file + `fsync` + `replace`).

## 4. Çfarë NUK prek — dhe pse

| e paprekur | arsyeja |
|---|---|
| **`schema_migrations`** | Provuar empirikisht: po ta fshish, `db.migrate()` përplaset me `OperationalError: duplicate column name: evidence_json`. Skema e ndërtuar nga migracionet e vetë aplikacionit mbetet e vlefshme; `migrate()` pas fshirjes kthen `[]` (idempotent). |
| **`ctrader_tokens`** | Kredencialet e broker-it ruhen në `state.json`. Koment në kod: *"cTrader invalidates the old refresh token, so the new pair must survive restarts"* — fshirja e skedarit do të humbte çiftin e vlefshëm dhe do të thyente lidhjen. |
| **`telegram_checked`** | Po të hiqej, `telegram_check()` do të dërgonte një mesazh "✅ Telegram-i u lidh" pas rinisjes — pikërisht ajo që kjo fshirje duhet ta parandalojë. |
| **`telegram_update_offset`** | Parandalon riluajtjen e komandave historike. Ruhet për siguri edhe pse `poll()` nuk i ekzekuton kur mungon. |
| mënyra e punës, `live_enter_now`, LIVE | Komanda nuk i lexon për t'i ndryshuar dhe nuk i shkruan. Testi verifikon `operating_mode`, `mode` dhe `live_enter_now_enabled` para dhe pas. |
| cilësimet e lajmeve, variablat e mjedisit | Preken vetëm variablat e mjedisit **nuk** preken; asnjë `os.environ` nuk shkruhet. |
| DB path `/data/zf_v6.db`, volumi Railway, repo, Gemini skill | Asnjë skedar DB nuk fshihet nga sistemi i skedarëve; fshihen vetëm rreshtat. Volumi nuk preket. |

## 5. Përgjigjja

Komanda kthen një përmbledhje të vetë lexuar nga baza e të dhënave pas fshirjes, jo një premtim:

```
FSHIRJA E PLOTË — përfundoi.

SQLite: u fshin 3 rreshta (zf_agent_reports=1, zf_events=1, zf_setups=1).
SQLite tani: zf_agent_reports=0, zf_events=0, zf_outbox=0, zf_signals=0, zf_setups=0,
              zf_legacy_watches=0, zf_event_log=0, zf_post_signal=0, zf_replay_runs=0,
              zf_shadow_comparisons=0.
integrity_check=ok · schema_version=5 · vakuum=ok · schema_migrations=5 (e ruajtur).
Të dhënat e vjetra u pastruan: ilos_setups 1→0, journal_entries 1→0, v6_watches 1→0, …
U ruajtën të paprekura: ctrader_tokens, telegram_checked, telegram_update_offset.
Regjistrat JSON: confirmation.jsonl, hybrid.jsonl.
Radha e ngjarjeve: u hoqën 0 ngjarje në pritje.
Disku /data: … MiB të lira nga … MiB (…% përdorur); SQLite … MiB.
Asnjë njoftim i vjetër nuk është në radhë. Asgjë nuk u regjistrua, nuk u ndryshua mënyra e punës
dhe LIVE mbetet siç ishte.
```

Çdo hap është në `try/except` më vete: nëse një hap dështon, përgjigjja e thotë shprehimisht
(`DËSHTOI (Type: …)`) në vend që të pretendojë sukses. Nëse SQLite nuk hapet fare, përgjigjja thotë
`NUK u prek (nuk u hap: …)` — kurrë "u fshi".

## 6. Verifikimi nga operatori

Përgjigjja e komandës është lexim i bazës, por verifikimi i plotë bëhet me komandat diagnostikuese
ekzistuese, pa prekur asgjë:

1. `/health` — `status: ok`, `v6_watches: 0`, `v13_setups: 0`, `trading: false`.
2. `get_confirmation_status` — asnjë setup aktiv i vjetër.
3. `/watch` — "Asnjë watch ose ndjekje aktive e regjistruar."
4. Disku: rreshti `Disku /data: …` në përgjigjen e `/fshije PO`.

## 7. Kufizimi i njohur (i vetmi)

`hybrid.seen` është dedup-i i kandidatëve HYBRID dhe pastrohet (historiku duhet zero). `live.step()`
pranon vetëm një urhër të vendosur brenda **10 minutave** të fundit
(`o["placed_t"] < now - 10 * core.MIN`). Pra, nëse `CLAUDE_TASK_URL` **dhe** `CLAUDE_TASK_TOKEN` janë të
vendosura në production, një kandidat i zbuluar në ≤10 minutat para rinisjes mund të rizbulohet një
herë pas rinisjes. Kjo nuk është një njoftim i vjetër (radha e njoftimeve është bosh), por është një
rivlerësim i dytë i të njëjtit formimi.

Nëse operatori kërkon zero absolut, alternativa është ruajtja e `hybrid.seen` — por ajo mban historik,
gjë që bie ndesh me kërkesën "zero monitoring history". Komanda zbaton kërkesën siç u dha.

## 8. Testet

`test_full_reset_command.py` (i shtuar në `.github/workflows/ci-python313.yml`) mbulon:
(a) refuzimin për çdo thirrës të paautorizuar; (b) refuzimin e `PO` pa parapamje dhe argumenteve të
pasakta; (c) parapamjen si veprim vetëm-leksim me numërime reale; (d) zbrazjen e çdo tabele në rendin e
duhur me `schema_migrations` të ruajtur, `integrity_check=ok`, `schema_version=5` dhe `migrate()`
idempotent; (e) zbrazjen **vendi për vendi** e kutisë `confirm` me identitet të ruajtur; (f) ruajtjen
bajt-për-bajt të kredencialeve dhe offset-eve; (g) zero njoftime të vjetra pas dhe heqjen e regjistrave
JSONL; (h) pandryshueshmërinë e mënyrës/LIVE/lajmeve; (i) idempotencën dhe skadimin e dritares.

Të gjitha të dhënat e testit janë sintetike në një direktor të përkohshëm. Asnjë qasje në production,
asnjë Telegram i vërtetë, asnjë thirrje broker-i, asnjë kod urhërsh.

```bash
python test_full_reset_command.py
```
