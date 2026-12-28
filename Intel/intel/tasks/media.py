from __future__ import annotations

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import RoundResult
from intel.tasks import _resources, process
from intel.tasks._stage import chain, late, stage_task


def run_video_summaries(db: Database, settings: IntelSettings) -> RoundResult:
    return late('intel.process.videos:summarize_videos')(db, _resources.llm_client(db, settings))


def chain_new_videos(_db: Database, result: RoundResult) -> None:
    if result.saved > 0:
        chain(process.enrich)
        chain(summarize_videos)


summarize_videos = stage_task('media.summarize_videos', 'video_summaries', run_video_summaries)
listen_to_videos = stage_task('media.listen_to_videos', 'video_speech',
                              late('intel.ingest.listening:run_listening_round'), chain_new_videos)
back_up = stage_task('media.back_up', 'backup', late('intel.backup:run_backup_round'))
