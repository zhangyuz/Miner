# Reliable reports, live quotes, signals and exports (approved 2026-12-30)

Risk: ordinary, Story 4 high (it writes to GitHub). Production containers and the switch of the exports need their own yes.

## Story 1: the close report is complete, and says why when it is not
- [x] A report without news to retell asks the model nothing and sends no health mail. The mail of 2026-12-30 17:50 ET
      was such a false alarm: only themes were left, and an empty answer counted as a failure.
- [x] While the model gives no answer, the close report waits for its next run. The last run sends it as it is.
- [x] The health mail names the reason, for example the reached cap.

## Story 2: live quotes
- [x] A page that stops reading is dropped after 5 s and holds up no other page for longer.
- [x] The service starts without Redis, and the quotes come once Redis is there.
- [x] A page that closes while Redis is away leaves no room behind.
- [x] `0700.HK` gets live quotes. `BRK.B` and `BRK-B` are both served, and the end of one does not stop the other.
- [x] When Yahoo ends the connection, the quotes come back. Until now the reader thread tried to join itself and died.

## Story 3: evening signals are judged again with the final bars
- [x] After the settling at 07:00 ET the wedge states of the settled sessions are judged again.
- Market breadth needs nothing: the constituents of a session are published a day later, so its breadth is computed on
  the next evening from settled bars. Recomputed on 2026-12-30 for eight sessions: no difference.
- Of 900 tickers of 2026-12-29 one state differed (`pop`, now `none`). The scan mail is not sent again.

## Story 4: exports without history (open, a change of its own)
- [ ] The maintainer publishes the exports as one commit on top of `main` to the branch `data-exports`, replacing the
      commit before. Without a change it pushes nothing. A failed export publishes nothing.
- [ ] The page build takes the code from `main` and the exports from `data-exports`, when that branch exists.
- Switch (needs a yes): 1. merge, 2. new maintainer container, 3. after its first push and a good page build, remove
  `StkGuru/public/api/v1/data` from `main`. Way back: old container, delete `data-exports`.

## Story 5: cleanup
- [x] Old copies of code in the review folder are deleted (done, 8.8 GB), outdated lines leave the backlog and the TODO,
      three settings of `GeminiCLIConfig` that nobody sets are gone, the local repository is repacked.
