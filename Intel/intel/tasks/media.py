"""Long video work (queue ``intel_media``, concurrency 1): minutes per video, so it has a worker of its own, whose
process ends after every task and gives the speech model's memory back."""
from __future__ import annotations

from minerworkers import app
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import RoundResult
from intel.tasks import process
from intel.tasks._stage import outcome, run_stage, time_limits


def run_video_summaries(db: Database, settings: IntelSettings) -> RoundResult:
    """``intel.process.videos``: Chinese summaries of videos with a transcript."""
    from intel.llm import make_client  # pylint: disable=import-outside-toplevel
    from intel.process import videos  # pylint: disable=import-outside-toplevel
    return videos.summarize_videos(db, settings, make_client(db, settings))


def run_video_speech(db: Database, settings: IntelSettings) -> RoundResult:
    """``intel.ingest.listening``: speech recognition of a video without subtitles."""
    from intel.ingest import listening  # pylint: disable=import-outside-toplevel
    return listening.run_listening_round(db, settings)


def chain_new_videos(_db: Database, settings: IntelSettings, result: RoundResult) -> None:
    """New videos are enriched and summarized right away."""
    if result.saved > 0:
        for task in (process.enrich, summarize_videos):
            task.apply_async(expires=settings.runtime.chain_expires_minutes * 60)


@app.task(ignore_result=True, **time_limits('video_summaries'))
def summarize_videos() -> bool | None:
    return outcome(run_stage('video_summaries', run_video_summaries))


@app.task(ignore_result=True, **time_limits('video_speech'))
def listen_to_videos() -> bool | None:
    return outcome(run_stage('video_speech', run_video_speech, then=chain_new_videos))
