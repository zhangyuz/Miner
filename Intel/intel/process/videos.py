from __future__ import annotations

from datetime import datetime, timedelta

from detonator import get_logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pymongo.database import Database

from intel.contracts import RoundResult, SourceKind, Stance, VideoView, YoutubeStatus, YoutubeVideo, utcnow
from intel.llm import prompts
from intel.llm.base import LLMClient, LlmResult, Outcome
from intel.sources import channel_id_of, enabled_sources
from intel.store import find, set_fields

SUMMARIES_PER_ROUND = 3
MAX_AGE_DAYS = 7
MAX_ATTEMPTS = 3
MIN_TRANSCRIPT_CHARS = 200
MAX_TRANSCRIPT_CHARS = 60_000
MAX_POINTS = 10
MAX_VIEWS = 12
POINT_CHARS = 200
SUMMARY_CHARS = 500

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
    points_zh: list[str] = Field(
        description='按重要性排列的要点，3 到 8 条，每条一句话，不超过 100 字，保留具体数字和理由')
    views: list[ViewOut] = Field(description='作者明确表态的标的，最多 10 个，按重要性排列；没有就给空列表')


def _document(video: YoutubeVideo, channel: str) -> str:
    text = video.transcript[:MAX_TRANSCRIPT_CHARS]
    if len(video.transcript) > len(text):
        text += '\n[the transcript is cut off here]'
    return (f'title: {video.title}\nchannel: {channel}\npublished: {video.published_at:%Y-%m-%d}\n'
            f'transcript, without punctuation or speakers, possibly with wrongly recognised words:\n{text}')


def _view(out: ViewOut) -> VideoView:
    fields = {'name': out.name.strip()[:POINT_CHARS], 'stance': out.stance,
              'reason_zh': out.reason_zh.strip()[:POINT_CHARS]}
    try:
        return VideoView(symbol=out.symbol or '', **fields)
    except ValidationError:
        return VideoView(**fields)


def _summary_fields(out: VideoSummaryOut) -> dict:
    points = [point.strip()[:POINT_CHARS] for point in out.points_zh if point.strip()]
    return {'summary_zh': out.summary_zh.strip()[:SUMMARY_CHARS], 'summary_points': points[:MAX_POINTS],
            'summary_views': [_view(view) for view in out.views[:MAX_VIEWS]]}


def _waiting(db: Database, channels: dict[str, str], now: datetime) -> list[YoutubeVideo]:
    long_enough = {'$expr': {'$gte': [{'$strLenCP': '$transcript'}, MIN_TRANSCRIPT_CHARS]}}
    return find(db, YoutubeVideo, {'status': YoutubeStatus.TRANSCRIBED.value, 'summarized_at': None,
                                   'channel_id': {'$in': list(channels)},
                                   'published_at': {'$gte': now - timedelta(days=MAX_AGE_DAYS)},
                                   'summary_attempts': {'$not': {'$gte': MAX_ATTEMPTS}}, **long_enough},
                sort=[('published_at', -1)], limit=SUMMARIES_PER_ROUND)


def _model_answered(result: LlmResult) -> bool:
    return result.usage is not None


def summarize_videos(db: Database, client: LLMClient) -> RoundResult:
    result = RoundResult()
    if not client.available:
        result.skip(f'videos: summaries wait: {Outcome.UNAVAILABLE}')
        return result
    channels = {channel_id_of(source): source.name for source in enabled_sources(db, SourceKind.YOUTUBE)}
    for video in _waiting(db, channels, utcnow()):
        answer = client.generate('video_summary', VideoSummaryOut,
                                 prompts.summarize_user(_document(video, channels[video.channel_id])),
                                 system=prompts.SUMMARY_SYSTEM)
        if answer.outcome in _WAIT:
            result.skip(f'videos: summaries wait: {answer.outcome}')
            break
        if not _model_answered(answer):
            result.fail(f'video summary: {answer.error}')
            break
        attempts = video.summary_attempts + 1
        fields = _summary_fields(answer.value) if answer.ok else {}
        if fields.get('summary_zh'):
            fields['summarized_at'] = utcnow()
            result.saved += 1
        else:
            fields = {}
            _log.warning('video %s: no usable summary (%s: %s)', video.video_id, answer.outcome, answer.error)
            if attempts == MAX_ATTEMPTS:
                result.skip(GIVEN_UP_NOTE)
        set_fields(db, YoutubeVideo, {'video_id': video.video_id}, summary_attempts=attempts, **fields)
    return result
