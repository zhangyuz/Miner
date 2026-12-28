from __future__ import annotations

import logging
from functools import cache, partial

from detonator import send_html_email
from pymongo.database import Database

from intel.contracts import Alert, Item
from intel.deliver.brief import distinct, evidence, shared_tickers
from intel.deliver.mailing import EMAIL_CHANNEL, LOG_CHANNEL, HtmlSend, send
from intel.deliver.render import TEXT_CHARS, TITLE_CHARS, Rendered, Section, cut, render, tickers_line, time_et
from intel.deliver.summary import day_summary
from intel.llm.base import LLMClient
from intel.mail import mail_each, mail_receivers
from intel.process.breaking import BreakingPayload
from intel.process.stories import author_key
from intel.store import get

log = logging.getLogger(__name__)

ITEMS_PER_ALERT = 3
_TRIGGER_ZH = {'authors': '多位作者', 'flash': '单条快讯'}


def _headline(item: Item) -> str:
    return item.title.strip() or item.text


def render_breaking(payload: BreakingPayload, summary: Section | None = None) -> Rendered:
    story = payload.story
    alone = len({author_key(i) for i in payload.items}) == 1
    sure = '未确认' if not story.breaking_confirmed_at else '单一来源' if alone else '已确认'
    facts = (('发生什么', cut(story.breaking_what, TEXT_CHARS)), ('为何重要', cut(story.breaking_reason, TEXT_CHARS)),
             ('相关股票', tickers_line(shared_tickers(payload.items))))
    posts = distinct(payload.items, _headline)[:ITEMS_PER_ALERT]
    sources = tuple(evidence(payload.names[i.item_id], i.published_at, cut(_headline(i), TITLE_CHARS), i.url)
                    for i in posts)
    return render(story.title_zh, time_et(payload.at),
                  [Section(rows=tuple(f for f in facts if f[1])), Section('来源', sources), *filter(None, [summary])],
                  story.story_id,
                  subject=('【突发】' if story.breaking_confirmed_at else '【突发·未确认】') + story.title_zh,
                  badge=f'突发 · {sure}', note=f'首次 {time_et(story.first_seen)} · {story.author_count} 位作者 · '
                                             f'由{_TRIGGER_ZH[payload.trigger]}触发')


class EmailSender:
    def __init__(self, db: Database, client: LLMClient, sender: HtmlSend = send_html_email):
        self._db, self._sender = db, sender
        self._summary = cache(partial(day_summary, db, client))
        self._receivers = mail_receivers()
        self.channel = EMAIL_CHANNEL if self._receivers else LOG_CHANNEL

    def send(self, payload: BreakingPayload) -> bool:
        if not self._receivers:
            log.warning('no INTEL_MAIL_RECEIVERS; breaking alert logged only:\n%s', render_breaking(payload).text)
            return True
        alert = get(self._db, Alert, alert_id=payload.alert_id)
        if alert is not None and EMAIL_CHANNEL in alert.channels:
            return True
        rendered = render_breaking(payload, self._summary(payload.at))
        return mail_each(self._db, payload.alert_id, self._receivers, lambda to: send(self._sender, rendered, to))
