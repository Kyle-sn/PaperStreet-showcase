# DEPLOYMENT_INCIDENTS.md

What went wrong while standing up the VM+Pi paper-trading deployment (`DEPLOYMENT.md`), September-October 2026, and what each incident changed. Incidents 1-9 are from the initial build; 10-17 were found after the two canary engines went live on the paper account in October. Distilled from the step-by-step build log and commit history kept in the private working repo; host identifiers, account numbers, and resource IDs are omitted.

Every incident below was found on the **paper** account. No live capital was involved at any point.

---

## 1. Orders rejected at submission stayed `PENDING` forever

- **Symptom:** The first soak order was rejected with IBKR error 321 ("API interface is currently in Read-Only mode"). The `orders` row never left `PENDING`.
- **Cause:** Two things. Gateway's Read-Only API defaults to *on* for a fresh install, and IBC's `ReadOnlyApi=` left blank means "don't touch the existing setting." Separately, a rejection that happens before an order enters the book never fires `orderStatus`, so nothing ever updated the row.
- **Fix:** `ReadOnlyApi=no` in IBC's `config.ini`. `ib_app.py::error()` now marks the row `REJECTED` (and alerts) for an explicit allowlist of rejection codes, currently just 321.
- **Lesson:** The first version of the fix treated *any* non-farm-status error as a rejection. It then raced a legitimate order in the same soak run: error 399 is an advisory ("queued until market open"), not a rejection. The allowlist only grows one *observed* code at a time.

## 2. The live loop never created its database

- **Symptom:** On a fresh clone, every account snapshot, position snapshot, and bar-cache write failed with `no such table`. Each failure was caught and logged, never fatal.
- **Cause:** Every research entrypoint called `initialize_db()`. `run_live.py` didn't.
- **Fix:** `run_live.py::main()` calls it at startup (idempotent).
- **Lesson:** "Catch, log, continue" on a persistence path can mean the system runs with zero persistence and nobody notices.

## 3. One fill overwrote six unrelated order rows

- **Symptom:** When the soak's real fill arrived, `status='Filled'`, `filled_quantity=65`, and the fill price were written onto six `orders` rows. One was a stale, never-filled `SELL` from an earlier smoke test.
- **Cause:** `ib_order_id` resets to 1 on every Gateway restart, and there had been several restarts. `update_order_status_by_ib_id()` wrote `WHERE ib_order_id = ?` with no other qualifier.
- **Fix:** Correlate on `ib_perm_id` (globally unique) once known. Before that, fall back to the *newest* row with that `ib_order_id`, since a row is always inserted right before `placeOrder()`. Updates now resolve one row and write by primary key. A regression test reproduces the six-row scenario (`tests/test_database.py`).

## 4. A restart while an order was working would have doubled it

- **Symptom (found by inspection mid-soak, before it happened):** The engine's duplicate-signal suppression was in-process memory only. A restart while a `BUY` was still `PreSubmitted` would see `position == 0` and submit a second `BUY`.
- **Why it mattered:** `Restart=always` under systemd automates exactly that restart.
- **Fix:** At startup, `orders/order_handler.py::reconcile_open_orders()` asks IBKR for open orders (`reqOpenOrders`) and seeds the dedup state from any working order. `openOrder()` also self-heals the DB row's status without touching fill fields it has no data for. This blocked the systemd cutover until it landed.

## 5. No recovery from a dropped connection

- **Symptom (found by inspection):** Nothing handled `connectionClosed` or codes 1100/1102, and nothing ever called `connect()` again. Once the socket died, the trading loop's broad `except` would have retried the same doomed call every 5 seconds forever.
- **Fix:** `Session.reconnect()` rebuilds the connection from scratch, and `run_live.py::reconnect_with_backoff()` backs off 5s → 10s → 30s → 60s, generating no signals while either connection is down. Resuming before the account state is resynced is safe because the RiskGate's liveness rule already rejects orders on a stale heartbeat.
- **Validated live:** Killed Gateway's JVM mid-session. The engine backed off cleanly, evaluated zero bars during the outage, reconnected when Gateway came back, and re-read the position from a fresh broker callback.

## 6. `AutoLogoffTime` fired five hours early, and nobody noticed for six and a half hours

- **Symptom:** Gateway shut down at 11:30am ET, mid-session. The engine sat in its reconnect loop, correctly doing nothing, for ~6.5 hours until someone happened to check.
- **Cause:** IBC's `AutoLogoffTime` resolves against *Gateway's own* `jts.ini` `TimeZone`, not the OS timezone. On the fresh VM that was `Africa/Abidjan` (UTC+0), so `03:30 PM` (ported as a literal string from a Windows box running on Central time) fired at 15:30 UTC.
- **Fix:** `TimeZone=America/New_York` in `jts.ini`; `check_drift.sh` now spot-checks it. The schedule later moved to systemd entirely (incident 7).
- **Lesson:** This is the failure mode `DEPLOYMENT.md` §1 calls the most likely way to lose money in year one: a silently dead process. It was the concrete argument for building the off-box dead-man's switch next.

## 7. `Restart=always` undid the daily shutdown

- **Symptom:** The `gateway-ibc` restart counter went up by exactly one every day at 4:30pm ET. Gateway was connected nearly 24/7 while the docs said "market hours only."
- **Cause:** `AutoLogoffTime` shut Gateway down cleanly as designed. systemd can't tell a scheduled exit from a crash, so it restarted Gateway ~10s later and IBC logged straight back in.
- **Fix:** systemd now owns the schedule. `paperstreet-trading-{start,stop}.timer` issue `systemctl start`/`stop` Mon–Fri at 07:30/15:30 America/Chicago, and neither service is boot-started. A deliberate `systemctl stop` is never undone by `Restart=always`. `AutoLogoffTime` stays in `config.ini` only as a redundant backstop.
- **Follow-up:** IBC exits 143 (128+SIGTERM) on a requested shutdown, so every scheduled stop left `gateway-ibc` in `failed`. Fixed with `SuccessExitStatus=143`.

## 8. The dead-man's switch paged on scheduled downtime

- **Symptom:** A real `heartbeat_loss` alert ~3.7 minutes after the 3:30pm stop timer.
- **Cause:** The switch only checked "how old is the last engine log line." Once the engine was deliberately down outside trading hours, that would have meant alerts every weeknight, reminders every 15 minutes overnight, and all weekend. That's the alert fatigue a dead-man's switch exists to prevent.
- **Fix:** The script computes the same Mon–Fri 07:30–15:30 America/Chicago window, plus a 5-minute startup grace. It *tracks* staleness continuously but only *sends* alerts inside the window, so a failure to come back up at 07:30 still pages.
- **Caught before shipping:** In bash arithmetic, a zero-padded `HHMM` like `0800` parses as octal, and `8`/`9` aren't octal digits, so the script would have aborted at 8am and 9am. It now forces base 10 with `$((10#$hhmm))`.

## 9. The Gateway password leaks through process listings

- **Symptom:** IBC 3.24.2 always launches the JVM with the password as a literal command-line argument. `ps aux`, `pgrep -a`, and even `systemctl status gateway-ibc` (which lists the cgroup's command lines) print it. This happened more than once during the build.
- **Decision:** Accepted for the paper account (no IBC-internal workaround on this version). This must be revisited before anything touches a live account.
- **Practice:** Check Gateway with `pgrep -x`, `ss -tlnp`, `systemctl show --property=`, or `journalctl` only.

---

## Found running the canary harness (October 2026)

The two canary strategies (`canary_metronome` on SPY, `canary_zrevert` on QQQ) exist to exercise the order path on the paper account. They did, and found the following.

## 10. The first start of a stateless strategy replayed a week of history as live bars

- **Symptom:** Both canary engines placed unintended orders on their first-ever start. SPY ended the day 22 shares long instead of flat.
- **Cause:** Warm-up was a no-op for a strategy with `warmup_bars == 0`, so the bar feed's cursor stayed unset. The first poll then had nothing to filter against and treated the entire multi-day trailing window (~129 five-minute bars) as newly completed, firing an order for every historical 30-minute action point.
- **Fix:** Warm-up always polls once and discards the result, purely to seed the cursor past whatever is already complete.

## 11. The working-order guard could block the exit it was protecting

- **Symptom:** A flatten order could be suppressed by the very working order it was trying to get out from under.
- **Cause:** The guard checked only `blocking`, not `role`. Exits default to `blocking=True` like any other signal.
- **Fix:** The guard applies only to `role="open"`. A `role="reduce"` signal always goes through.

## 12. A quiet account looked like a dead connection

- **Symptom:** Orders were rejected about seven minutes after every start on an account with nothing happening.
- **Cause:** IBKR pushes account values only on change, so the heartbeat the liveness rule keyed on stopped refreshing.
- **Fix:** `Session.poll_liveness()` actively probes every 120s (`reqCurrentTime` for the connection, a one-shot account summary for the account heartbeat). The liveness rule checks both timestamps with distinct reject reasons and fails closed on a missing probe. `start_engines.sh` also waits for Gateway's API socket instead of relying on `Restart=always` after a guaranteed first-start connect timeout.

## 13. Without real-time data, "5-minute bars" arrive eleven minutes late

- **Symptom:** The end-of-day invariant check was always short by two bars, and a flatten keyed to the last bar of the session would have filled after the close.
- **Cause:** With no real-time API subscription, IBKR serves 5-minute historical bars about 11 minutes late (error 2188).
- **Fix:** The canary flatten moved to the 15:35 bar and the EOD check to close + 20 minutes. A real-time subscription is a roadmap item. Any strategy that needs timely entries cannot go live without it.

## 14. Every `error()` callback was off by one field

- **Symptom:** Code-keyed handling (farm-status info codes, order rejection 321) never matched. A rejected historical request waited out its full timeout and alerted with a generic "no data returned".
- **Cause:** `IBApp.error()` used the pre-10.x ibapi signature, so every field was shifted by one under ibapi 10.x.
- **Fix:** Corrected signature; the rejecting error is recorded and ends the wait immediately; callers get a `HistoricalDataError` that separates rejection, timeout and zero bars; one retry except for error 200.

## 15. A cancelled order silenced a strategy until restart

- **Symptom:** After a limit order was cancelled, `canary_metronome` lost six SPY signals.
- **Cause:** A cancel or fill reported only via `orderStatus` left the `openOrder` entry marked "Submitted", so the working-order guard kept suppressing the symbol.
- **Fix:** `IBApp.open_orders` holds working orders only. Terminal statuses remove entries, and the registry is cleared before startup and EOD reconciliation so IBKR's reply is the source of truth.

## 16. A crash that left the process alive

- **Symptom:** The engine was `active` in systemd but logged nothing, and `Restart=always` never fired.
- **Cause:** An exception escaping `main()` before its `try/finally` (for example during warm-up) left ibapi's non-daemon socket reader thread running.
- **Fix:** `run_main()` alerts (`engine_crashed`) and hard-exits 1. `SystemExit(78)` for a bad config passes through untouched so systemd's `RestartPreventExitStatus` still stops the crash loop.

## 17. Smaller operational misses

- **The backup script lost its exec bit.** It was tracked as mode `100644`, so a `git pull` on the VM stripped the hand-applied `+x` and the backup unit failed `203/EXEC` on two nights. Scripts run by a unit are now tracked `100755`.
- **The dead-man's switch flagged healthy engines after a log rotation.** The manifest line is logged once each morning; a mid-day rotation of the remote journal stranded it in an archived file, so the switch saw no expected instances and reported every running engine as unexpected. It now reads the whole journal directory and caches the last good manifest.
- **A position read raced the account callback.** A one-off cutover script read the broker position right after connecting, before `updatePortfolio` had delivered anything, and saw zero for a 999-share holding. It now waits for account data first.

---

## Smaller gotchas

- **IBC expects the IB directory layout.** Installing Gateway straight into `~/Jts/ibgateway` fails. IBC wants `~/Jts/ibgateway/<version>/jars`.
- **Headless Gateway still needs X libraries.** Under Xvfb on a bare Ubuntu 24.04 image, the JVM also needed `libxi6 libxrender1 libxtst6 libxext6`.
- **Gateway's "stable" installer channel moves.** The VM got 10.50 while the Windows box had 10.51 a day earlier. The API surface is what matters, but it isn't pinned.
- **`systemd-journal-remote` on arm64** had a stale exact-version dependency on `libsystemd-shared`. The binary was verified against the installed library, then installed with `dpkg -i --force-depends` rather than downgrading a security-patched package. It was configured for plain HTTP since the tailnet already encrypts the transport.
- **Git Bash mangles SSM parameter names.** MSYS path conversion rewrote the leading `/` of `/paperstreet/...` into a Windows path, which surfaced as a confusing `ValidationException`. Prefix with `MSYS_NO_PATHCONV=1`.
- **Paper accounts come pre-seeded.** A 999-share QQQ position with no matching `orders` rows turned out to be IBKR's demo holding on a fresh paper account, not something the system created.
