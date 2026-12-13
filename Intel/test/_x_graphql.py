"""Synthetic ListLatestTweetsTimeline GraphQL pages for twscrape's real parser (WP1.1 tests).

Shapes follow what ``twscrape.models.parse_tweets`` reads (legacy tweet/user objects inside
``data.list.tweets_timeline.timeline.instructions[].entries``). Ids and handles are synthetic.
"""
from __future__ import annotations

_USER_IDS: dict[str, str] = {}


def user(handle: str) -> dict:
    uid = _USER_IDS.setdefault(handle, str(100 + len(_USER_IDS)))
    return {'__typename': 'User', 'rest_id': uid, 'legacy': {
        'id_str': uid, 'screen_name': handle, 'name': f'{handle} display', 'description': '',
        'followers_count': 1000 + int(uid), 'friends_count': 1, 'statuses_count': 1,
        'favourites_count': 1, 'listed_count': 0, 'media_count': 0, 'location': '',
        'profile_image_url_https': f'https://pbs.example/{handle}.jpg'}}


def tweet(i: int, handle: str = 'synth_alpha', *, quoted: dict | None = None,
          reply_to: int | None = None, profile: bool = True) -> dict:
    """A tweet result. ``profile=False``: X sent no profile for its author (twscrape then
    builds a placeholder user when a referencing tweet names the handle)."""
    author = user(handle)
    legacy = {'id_str': str(i), 'created_at': 'Fri Dec 11 14:30:00 +0000 2026',
              'full_text': f'synthetic tweet {i}', 'lang': 'en', 'reply_count': 0,
              'retweet_count': 0, 'favorite_count': 0, 'quote_count': 0,
              'conversation_id_str': str(reply_to or i), 'user_id_str': author['rest_id'],
              'entities': {}}
    obj = {'__typename': 'Tweet', 'rest_id': str(i), 'legacy': legacy}
    if profile:
        obj['core'] = {'user_results': {'result': author}}
    if quoted is not None:
        qid = quoted['rest_id']
        legacy['quoted_status_id_str'] = qid
        qhandle = quoted.get('_handle', 'i')
        legacy['quoted_status_permalink'] = {
            'expanded': f'https://x.com/{qhandle}/status/{qid}'}
        obj['quoted_status_result'] = {'result': {k: v for k, v in quoted.items()
                                                  if k != '_handle'}}
    if reply_to:
        legacy['in_reply_to_status_id_str'] = str(reply_to)
    obj['_handle'] = handle
    return obj


def _clean(t: dict) -> dict:
    out = {k: v for k, v in t.items() if k != '_handle'}
    if 'quoted_status_result' in out:
        out['quoted_status_result'] = {'result': _clean(out['quoted_status_result']['result'])}
    return out


def entry(t: dict) -> dict:
    return {'entryId': f'tweet-{t["rest_id"]}',
            'content': {'itemContent': {'tweet_results': {'result': _clean(t)}}}}


def module(eid: str, tweets: list[dict]) -> dict:
    return {'entryId': eid, 'content': {'items': [
        {'entryId': f'{eid}-tweet-{t["rest_id"]}',
         'item': {'itemContent': {'tweet_results': {'result': _clean(t)}}}} for t in tweets]}}


def page(entries: list[dict], bottom: str = 'synthetic-bottom') -> dict:
    cursor = {'entryId': f'cursor-bottom-{bottom}',
              'content': {'cursorType': 'Bottom', 'value': bottom}}
    return {'data': {'list': {'tweets_timeline': {'timeline': {'instructions': [
        {'type': 'TimelineAddEntries', 'entries': [*entries, cursor]}]}}}}}


def ids_page(ids, handle: str = 'synth_alpha') -> dict:
    """A page of plain tweets, one entry each, in the given order."""
    return page([entry(tweet(i, handle)) for i in ids])
