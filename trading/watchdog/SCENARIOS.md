# Paper runner: operational failure scenarios

Round 11, points 8–11. Each row names what fails, what must still hold, and the test that shows it.
The tests use the simulated Alpaca in `tests/trading/test_paper.py`.

| What fails | What must still hold | Test |
|---|---|---|
| GitHub's scheduler starts nothing for hours (2026-12-22: no start 13:07–19:07 UTC) | The watchdog Worker starts a run when none is queued or running, 09:25–15:50 New York | `watchdog.test.mjs`: missed morning, handoff gap |
| The runner dies with a position open, and the next start comes late (15:45) | Broker stop protects meanwhile; the late run closes it before the day stop expires; no re-entry, no second stop | `test_failure_scenarios`: runner dies … near the close |
| A run starts after the flatten time (15:55) | It flattens at once | `test_failure_scenarios`: start after the flatten time |
| Two starts back to back (watchdog plus schedule) | GitHub queues the second; each order is sent once; same ids | `test_failure_scenarios`: two starts; `test_paper`: `test_entry_ids_are_deterministic`, `test_second_caller_waits_for_a_working_exit` |
| A restart in mid-session | Today's bars are replayed without orders; the book is rebuilt from Alpaca, not memory | `test_paper`: `test_restart_replays_without_orders`, `test_handoff_keeps_state_across_runs`, `test_trade_count_survives_restarts` |
| GitHub API unreadable (control file, flatten and resume runs) | No new entry; exits still happen; ends flat | `test_paper`: `test_unreadable_control_*`; `test_failure_scenarios`: GitHub unreadable all day |
| Market data late or down | Late bars (>40 s) give no entry; stale price blocks entries; the broker's price is used for risk; nothing is entered if data never comes | `test_paper`: `test_bars_after_40s_are_stale`, `test_stale_price_blocks_entries`, `test_fresh_broker_price_is_used_when_bars_stall`; `test_failure_scenarios`: data down all session |
| The runner is not running at all | The server-side stop at Alpaca closes the position | `test_paper`: `test_broker_stop_closes_without_the_runner` |
| Stop leg missing, short or partial | Replaced; if replacement fails, no entries and liquidate | `test_paper`: `Protection` tests |
| Broker order history unreadable or truncated | Entries blocked; exits deferred, never dropped | `test_paper`: `test_unreadable_history_*`, `test_truncated_history_raises` |
| A watchdog loop on a holiday, a disabled config or a fault | At most one start per 30 minutes; after 3 short runs in a day, no more starts | `watchdog.test.mjs` |

## Heartbeat and lock

- **Lock:** the concurrency group `paper-trading` (flatten and resume use `paper-control`) keeps one runner at a time. A second start waits, then continues the session.
- **No duplicate orders:** client order ids are deterministic, so a repeated order is rejected by Alpaca as a duplicate.
- **Heartbeat:** the watchdog's `GET /status` is a heartbeat. It shows what the next tick would do, read from GitHub's run states (queued or running).
- **Runner heartbeat:** the runner marks its log every 20 seconds (`alive`), and `trading/session.py` reads the silences after the close. A hung runner is bounded by the job timeout (355 minutes); the independent closer still closes a position without a stop, and any position before the close.

## Overnight without a stop: narrowed, not closed

- Every stop is `time_in_force: day`, so it expires at the close.
- The independent closer (`trading/closer.py`, its own workflow and machine) closes what is left 3 minutes before the exchange's close, half days included.
- If neither it nor a runner is up then, a position stays open overnight unprotected. Both run on GitHub, so this happens when GitHub is down.
- A GTC stop would close it. It belongs to the exit study (`exit_mode`), which has no approval yet.

## Watchdog setup (owner, once; free plan)

1. Create a GitHub fine-grained token:
   - repository `mjeed279/my-ai-chat` only;
   - permission **Actions: read and write**, nothing else;
   - expiry of your choice.
2. In Cloudflare, add it to the `my-ai-paper-watchdog` Worker as the secret `GITHUB_TOKEN`. Do not put it in the repository or in chat.
3. Check `https://my-ai-paper-watchdog.<subdomain>.workers.dev/status`. Without the token it answers `watchdog idle`.
