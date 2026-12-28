from __future__ import annotations

from pymongo.database import Database

from intel.contracts import RoundResult
from intel.tasks import media, process
from intel.tasks._stage import chain, late, stage_task


def _enrich_new(_db: Database, result: RoundResult) -> None:
    if result.saved > 0:
        chain(process.enrich)


collect_x = stage_task('ingest.collect_x', 'x', late('intel.ingest.x:run_x_round'), _enrich_new)
collect_news = stage_task('ingest.collect_news', 'news', late('intel.ingest.news:run_news_round'), _enrich_new)
collect_youtube = stage_task('ingest.collect_youtube', 'youtube', late('intel.ingest.youtube:run_youtube_round'),
                             media.chain_new_videos)
collect_pictures = stage_task('ingest.collect_pictures', 'pictures', late('intel.ingest.pictures:run_pictures_round'))
collect_gdelt = stage_task('ingest.collect_gdelt', 'gdelt', late('intel.scoring.gdelt_breadth:run_gdelt_breadth_round'))
