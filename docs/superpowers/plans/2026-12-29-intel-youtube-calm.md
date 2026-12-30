# Epic: YouTube is asked less often, and two channels have a second way to their words

**Goal:** Fewer requests to YouTube, so that it refuses us less; a video of a channel with an official podcast gets its
transcript also while YouTube refuses; the owner hears of a refusal only when it lasts.

**Risk tier:** ordinary, but the download of an episode goes through the guard for foreign addresses: mutation checks on
that guard and on every function touched. **Approval:** once by the owner on 2026-12-29, with the merge, the push, the
update of miner-intel and the two podcast addresses in its sources.

## What was found on 2026-12-29
- YouTube refused at 19:30 and 21:00 New York and answered in between. A video without subtitles is asked for in every
  round, up to seven times in the first three hours, each time with two libraries.
- Of 12 videos of 美股投资网 with a transcript, 10 are in its podcast under a like title (0.76 to 1.0; other episodes
  reach 0.26), published 1 hour before to 25 hours after the video. Four of five long episodes of 硅谷101 are too, under
  the same title. Clips have no episode. The other channels have no podcast that is still published.
- An episode of 硅谷101 has up to 160 MB. YouTube never refused audio so far.

## Story 1: YouTube is asked less often
- [ ] A new video is first asked for about an hour after its publication and then once an hour: three times before its
      audio is heard, which happens as early as today, about three hours after the publication.
- [ ] After a refusal nobody asks YouTube for subtitles or audio for two hours. After a refusal of audio only the audio
      waits. An outage of the network or of YouTube costs only the round, as today.

## Story 2: an official podcast is heard in place of the YouTube audio
- [ ] A YouTube source can have the address of a podcast (`add-youtube <channel> --podcast <address>`).
- [ ] When such a video has no subtitles, the episode with a like title is heard; without one, or when the podcast
      fails, the audio of YouTube.
- [ ] While YouTube refuses, a video of such a channel older than three hours is heard from its podcast.
- [ ] Only the public web is asked for an episode, and it is written to the disk while it arrives.

## Story 3: a mail only when it lasts
- [ ] A refusal or an outage is told once YouTube has failed for three hours in a row; an answer in between ends the row.

## Afterwards
- [ ] Independent review, full suite on Python 3.12, merge, push, update of miner-intel, the two podcast addresses.
- [ ] A look at the first video that is heard from its podcast.
