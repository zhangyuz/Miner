from __future__ import annotations

import logging
from datetime import datetime

from intel.config import IntelSettings
from intel.contracts import Call, Theme, ThemeMetric
from intel.market_time import trade_date
from intel.scoring.scores import direction_contributions, reasons

log = logging.getLogger(__name__)

STAGE_ZH = {'nascent': '萌芽', 'emerging': '升温', 'mainstream': '主流', 'crowded': '拥挤见顶',
            'fading': '降温', 'dormant': '沉寂'}


def late_reason(day: str, created_at: datetime) -> str:
    created = trade_date(created_at)
    return '' if created <= day else f'补算：{int(created[4:6])}月{int(created[6:])}日生成，自该日收盘起评'


def decide_calls(theme: Theme, row: ThemeMetric, previous_stage: str | None, as_of: datetime, now: datetime,
                 settings: IntelSettings, cooled: frozenset[str] = frozenset()) -> list[Call]:
    cfg, day, out = settings.calls, f'{row.ts:%Y%m%d}', []
    for direction, score, min_score, stages in (('rise', row.rise_score or 0.0, cfg.rise_min_score, cfg.rise_stages),
                                                ('fade', row.fade_score or 0.0, cfg.fade_min_score, cfg.fade_stages)):
        changed_into = row.stage != previous_stage and row.stage in stages
        if score < min_score and (not changed_into or direction in cooled):
            continue
        why = [f'阶段变为{STAGE_ZH.get(row.stage, row.stage)}'] if changed_into else []
        why += [r.text for r in reasons(row, direction, settings.scores)]
        if not theme.basket:
            log.warning('theme %s qualified for a %s call but has no basket', theme.theme_id, direction)
        elif why:
            out.append(Call(
                theme_id=theme.theme_id, trade_date=day, as_of=as_of, created_at=now, direction=direction, score=score,
                stage=row.stage, reasons=[*why, *filter(None, [late_reason(day, now)])],
                contributions=direction_contributions(row.contributions, direction), basket=theme.basket))
    return out
