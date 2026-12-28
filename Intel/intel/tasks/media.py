"""Long video work (queue ``intel_media``, concurrency 1): minutes per video, so it has a worker of its own."""
from __future__ import annotations

from minerworkers import app
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import RoundResult
from intel.tasks._stage import outcome, run_stage, time_limits


def run_video_summaries(db: Database, settings: IntelSettings) -> RoundResult:
    """``intel.process.videos``: Chinese summaries of videos with a transcript."""
    from intel.llm import make_client  # pylint: disable=import-outside-toplevel
    from intel.process import videos  # pylint: disable=import-outside-toplevel
    return videos.summarize_videos(db, settings, make_client(db, settings))


@app.task(ignore_result=True, **time_limits('video_summaries'))
def summarize_videos() -> bool | None:
    return outcome(run_stage('video_summaries', run_video_summaries))
