# Excluded result: the lenient fake broker

`storm-lenient-broker-20261224.jsonl`: 330 seeds, `exit_mode: stop`, code of commit `25f5e50`.

- **What it said:** 48 of 112 sessions with partly filled entries over 5 s, instead of 108.
- **Why it does not count:** the fake broker let a cancelled entry take its waiting stop along. That has not been seen
  on Alpaca, and it saved the bot two requests. The better number came from the fake, not from the code.
- **What replaced it:** the default broker keeps that stop until it is cancelled too
  (`storm-stop-near-20261224.jsonl`: 108 of 112). `--family` switches the kinder broker on.
- **This is not the first file.** Claude overwrote the original before it was asked to keep it. This one was made again
  from the same commit and seeds, which decide everything; it gives the same 48.
