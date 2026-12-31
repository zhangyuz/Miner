# Intel: small fixes and the codes of all listed shares and funds

Approved by the owner on 2026-12-30 (items 3 and 4 of the open list). Risk: ordinary code.

- [x] **Codes.** The table `ticker` has the 3,541 shares whose prices are kept; TSM, BABA, SONY and all funds are missing.
      It also feeds the market breadth, so it stays as it is. The stage `listings` reads the two public files of
      Nasdaq's symbol directory (its FTP server; the website answers programs with a check for robots) twice a day
      into `intel_listing`. Such a code is known by its cashtag, by the names in
      `ticker_data` (台积电, Alibaba) and, unless it is a fund, by the model. Codes that mostly mean a coin, an index
      or a word (STRK, DAX, IPO) stay unknown. Baskets of themes keep to `ticker`.
      On 6,000 posts of ten days: 151 gain a code, none loses one. The first update reads the files before the new
      image starts, because a worker keeps its table of codes for a day.
- [x] **首发** is the first new report of the event, not the first of the day in a loose story.
- [x] **More than 100 events** are asked in several requests; the later ones know the lines of the earlier ones.
- [x] **Podcasts.** An episode is downloaded at most twice; one that cannot be heard costs no attempt at YouTube.
- [x] The note of 持续发酵 promises nothing about which report is shown; `$TSM-7%` is TSM.
- [x] Tests: headline without a text of the model, name of the source of a joined line.
- [x] Independent review, full suite on Python 3.12, merge, push, update of miner-intel.

Kept on purpose: `Story.title_zh` (the search of the web API reads it) and `breaking_candidate` (it stands in every
stored annotation, which allows no unknown field).
