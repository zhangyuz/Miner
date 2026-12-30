# Epic: YouTube is asked less often, and two channels have a second way to their words

**Goal:** Fewer requests to YouTube, so that it refuses us less; a video of a channel with an official podcast gets its
transcript also while YouTube refuses; the owner hears of a refusal only when it lasts.

**Risk tier:** ordinary, but the download of an episode goes through the guard for foreign addresses: mutation checks on
that guard and on every function touched. **Approval:** once by the owner on 2026-12-29, with the merge, the push, the
update of miner-intel and the two podcast addresses in its sources.

## What was found on 2026-12-29
- YouTube refused at 19:30 and 21:00 New York and answered in between. A video without subtitles is asked for in every
  round, up to seven times in the first three hours, each time with two libraries.
- 11 of the 16 known videos of 美股投资网 are in its podcast under a like title (0.76 to 1.0; other episodes reach
  0.26), up to 25 hours later. All 4 long episodes of 硅谷101 are too, an hour earlier and under the same title; its 12
  clips are not. For the other channels no podcast was found that is still published.
- An episode of 硅谷101 has up to 160 MB. YouTube never refused audio so far.

## Story 1: YouTube is asked less often
- [x] A new video is first asked for about an hour after its publication and then once an hour: three times before its
      audio is heard, which happens as early as today, about three hours after the publication.
- [x] After a refusal nobody asks YouTube for subtitles or audio for two hours. After a refusal of audio only the audio
      waits. An outage of the network or of YouTube costs only the round, as today.

## Story 2: an official podcast is heard in place of the YouTube audio
- [x] A YouTube source can have the address of a podcast (`add-youtube <channel> --podcast <address>`).
- [x] When such a video has no subtitles, the episode with a like title is heard; without one, or when the podcast
      fails or says nothing, the audio of YouTube. An episode belongs to the video whose title is most like it.
- [x] While YouTube refuses, a video of such a channel older than three hours is heard from its podcast.
- [x] Only the public web is asked for an episode, and it is written to the disk while it arrives.

## Story 3: a mail only when it lasts
- [x] A refusal or an outage is told once YouTube has failed for three hours in a row; an answer in between ends the row.

## Afterwards
- [x] Independent review in three rounds and the full suite on Python 3.12.
- [x] Merge and push.
- [x] Update of miner-intel, the two podcast addresses.
- [ ] A look at the first video that is heard from its podcast.

## Story 4 (approved the same evening): no mail for an outage of the channel lists in the evening
YouTube's server for the channel lists answered 503 for some or all channels on three evenings in a row, from 22:30 to
03:00 New York time on the longest one. A list holds the 15 newest videos, so that nothing is lost.
- [x] A channel whose list cannot be read is told after twelve hours, one that has never been read at once.
- [x] The stage youtube is down after six hours without any list, no longer after two.

## For the next batch
- A video that YouTube always refuses is never given up. While YouTube refuses, an episode without speech is fetched
  again about every hour, and only one video is heard after each pause.
- Five due videos are taken before it is checked which are worth listening to; an odd duration loses the whole feed for
  a video; a podcast address cannot be removed by command.
