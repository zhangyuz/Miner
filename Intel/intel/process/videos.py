"""Chinese summaries of videos with a transcript, for the briefs and Discord.

The annotation of a video is one sentence from the beginning of its transcript. This stage has the ``video_summary``
model read (nearly) all of it once and stores the result in ``YoutubeVideo.summary_*``. The daily cap of that purpose
bounds the cost; a video over it waits for a later round as long as it is younger than ``videos.max_age_days``.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from detonator import get_logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pymongo.database import Database

from intel.config import IntelSettings
from intel.config.defaults import VideosCfg
from intel.contracts import RoundResult, SourceKind, Stance, VideoView, YoutubeStatus, YoutubeVideo, utcnow
from intel.llm.base import LLMClient, LlmResult, Outcome
from intel.sources import channel_id_of, enabled_sources
from intel.store import find, set_fields

GIVEN_UP_NOTE = 'videos: a video could not be summarized and was given up; see the log'
_WAIT = (Outcome.OVER_BUDGET, Outcome.RATE_LIMITED, Outcome.UNAVAILABLE)

_log = get_logger('Intel.videos')


class _Out(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ViewOut(_Out):
    name: str = Field(description='个股、ETF、指数或板块的名称，用视频里的说法')
    symbol: str | None = Field(description='美股代码，大写，不带 $；没有美股代码或不确定时为 null')
    stance: Stance = Field(description='作者对它的态度')
    reason_zh: str = Field(description='作者的理由，一句话，不超过 80 字，保留价位和数字')


class VideoSummaryOut(_Out):
    summary_zh: str = Field(description='视频讲了什么、作者的核心结论，2 到 4 句，不超过 300 字，不能为空')
    points_zh: list[str] = Field(description='按重要性排列的要点，3 到 8 条，每条一句话，不超过 100 字，保留具体数字和理由')
    views: list[ViewOut] = Field(description='作者明确表态的标的，最多 10 个，按重要性排列；没有就给空列表')


def _document(video: YoutubeVideo, channel: str, cfg: VideosCfg) -> str:
    text = video.transcript[:cfg.max_transcript_chars]
    if len(video.transcript) > len(text):
        text += '\n[the transcript is cut off here]'
    return (f'title: {video.title}\nchannel: {channel}\npublished: {video.published_at:%Y-%m-%d}\n'
            f'transcript, without punctuation or speakers, possibly with wrongly recognised words:\n{text}')


def _view(out: ViewOut, cfg: VideosCfg) -> VideoView:
    fields = {'name': out.name.strip()[:cfg.point_chars], 'stance': out.stance,
              'reason_zh': out.reason_zh.strip()[:cfg.point_chars]}
    try:
        return VideoView(symbol=out.symbol or '', **fields)
    except ValidationError:
        return VideoView(**fields)


def _summary_fields(out: VideoSummaryOut, cfg: VideosCfg) -> dict:
    points = [point.strip()[:cfg.point_chars] for point in out.points_zh if point.strip()]
    return {'summary_zh': out.summary_zh.strip()[:cfg.summary_chars], 'summary_points': points[:cfg.max_points],
            'summary_views': [_view(view, cfg) for view in out.views[:cfg.max_views]]}


def _waiting(db: Database, cfg: VideosCfg, channels: dict[str, str], now: datetime) -> list[YoutubeVideo]:
    """Newest first. ``$not`` also finds videos stored before ``summary_attempts`` existed."""
    long_enough = {'$expr': {'$gte': [{'$strLenCP': '$transcript'}, cfg.min_transcript_chars]}}
    return find(db, YoutubeVideo, {'status': YoutubeStatus.TRANSCRIBED.value, 'summarized_at': None,
                                   'channel_id': {'$in': list(channels)},
                                   'published_at': {'$gte': now - timedelta(days=cfg.max_age_days)},
                                   'summary_attempts': {'$not': {'$gte': cfg.max_attempts}}, **long_enough},
                sort=[('published_at', -1)], limit=cfg.summaries_per_round)


def _model_answered(result: LlmResult) -> bool:
    """Whether the request may have cost something; if not, its failure says nothing about the video."""
    return result.ok or result.usd > 0 or result.outcome in (Outcome.REFUSED, Outcome.TRUNCATED)


def summarize_videos(db: Database, settings: IntelSettings, client: LLMClient) -> RoundResult:
    """Summarize a few videos; ``saved`` counts them. A video whose answers are unusable ``max_attempts`` times is given
    up with a note. A request that the model never saw fails the round."""
    cfg, result = settings.videos, RoundResult()
    if not client.available:
        result.skip(f'videos: summaries wait: {Outcome.UNAVAILABLE}')
        return result
    channels = {channel_id_of(source): source.name for source in enabled_sources(db, SourceKind.YOUTUBE)}
    for video in _waiting(db, cfg, channels, utcnow()):
        answer = client.summarize('video_summary', VideoSummaryOut,
                                  _document(video, channels[video.channel_id], cfg))
        if answer.outcome in _WAIT:
            result.skip(f'videos: summaries wait: {answer.outcome}')
            break
        if not _model_answered(answer):
            result.fail(f'video summary: {answer.error}')
            break
        attempts = video.summary_attempts + 1
        fields = _summary_fields(answer.value, cfg) if answer.ok else {}
        if fields.get('summary_zh'):
            fields['summarized_at'] = utcnow()
            result.saved += 1
        else:
            fields = {}
            _log.warning('video %s: no usable summary (%s: %s)', video.video_id, answer.outcome, answer.error)
            if attempts == cfg.max_attempts:
                result.skip(GIVEN_UP_NOTE)
        set_fields(db, YoutubeVideo, {'video_id': video.video_id}, summary_attempts=attempts, **fields)
    return result
