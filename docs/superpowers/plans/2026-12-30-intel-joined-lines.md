# Intel: what a joined line shows

Approved by the owner on 2026-12-30. Risk: ordinary code. The Minors of the review of
`2026-12-30-intel-one-line-per-event.md`.

- [x] A line that joins several events has the time and the address of the newest report of the events it tells, not of
      an older one that `same` added.
- [x] A code with a hyphen or a digit (`$BRK-B`) is read whole from a line told before.
- [x] Lists in `same` that share an event are one event.
- [x] Tests: a told line the model never read does not make a line old news; a near second report of the first event.
- [x] Independent review, full suite on Python 3.12, merge, push, update of miner-intel.
