"""Replay fetch from several machines at one shared, slow pace.

This machine coordinates. Each request runs on one node (over ssh, or here) in a throwaway ``python3`` that
needs no packages and leaves nothing behind. More nodes never mean more requests: one request is in flight at a
time, all nodes share one spacing, and a rate limit on any node pauses them all. A 401/403 is a decision by
GDELT, so it ends the fetch instead of moving on to another node.
"""
from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import random
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import NoReturn

import requests
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from intel.config.defaults import IntelSettings
from intel.contracts import utcnow
from intel.ingest.gdelt import BLOCKED_STATUSES, GdeltBlocked, GdeltDeadlineExceeded, is_rate_limited

log = logging.getLogger(__name__)

SSH = ('ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15')
SSH_FAILED, COMMAND_NOT_FOUND = 255, 127
SSH_GRACE_S = 30
ANSWER_GRACE_S = 10
MARK = 'miner-reply:'
MAX_SPACING_STRETCH = 1.5

_GET = '''
import json, signal, urllib.error, urllib.parse, urllib.request
url, params, headers, timeout, lifetime = json.loads({payload!r})
signal.alarm(lifetime)
request = urllib.request.Request(url + '?' + urllib.parse.urlencode(params), headers=headers)
try:
    answer = urllib.request.urlopen(request, timeout=timeout)
except urllib.error.HTTPError as error:
    answer = error
print('\\n' + {mark!r} + json.dumps(dict(status=answer.getcode(), text=answer.read().decode('utf-8', 'replace'))))
'''
_CONNECT = '''
import json, socket, urllib.parse
url = urllib.parse.urlsplit(json.loads({payload!r}))
socket.create_connection((url.hostname, url.port or 443), 15).close()
print('\\n' + {mark!r} + json.dumps('ok'))
'''


class NodeUnreachable(RuntimeError):
    """The node could not start the request, so GDELT never saw it."""


class ReplyLost(RuntimeError):
    """The request ran but its answer cannot be read, so it may have been a block."""


class PoolBusy(RuntimeError):
    """Another fetch already uses this state file."""


class Node(BaseModel):
    """``ssh``: a host alias or ``user@host`` that works without a password; None is this machine."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    name: str = Field(pattern=r'^[\w.-]+$')
    ssh: str | None = Field(None, pattern=r'^[A-Za-z0-9_][\w.@-]*$')


def load_nodes(path: Path | str) -> list[Node]:
    nodes = TypeAdapter(list[Node]).validate_json(Path(path).read_text())
    if not nodes or len({n.name for n in nodes}) != len(nodes) or len({n.ssh for n in nodes}) != len(nodes):
        raise ValueError('the nodes file needs at least one node, with distinct names and machines')
    return nodes


@dataclass(frozen=True)
class Reply:
    """The part of ``requests.Response`` that ``GdeltClient`` reads."""
    status_code: int
    text: str


def _run_on(node: Node, script: str, payload: object, timeout: float) -> object:
    """What ``script`` prints behind ``MARK``; a login banner around it is ignored."""
    command = [sys.executable, '-I', '-'] if node.ssh is None else [*SSH, '--', node.ssh, 'python3 -I -']
    try:
        done = subprocess.run(command, input=script.format(payload=json.dumps(payload), mark=MARK), text=True,
                              capture_output=True, encoding='utf-8', timeout=timeout + SSH_GRACE_S, check=False)
    except subprocess.TimeoutExpired as exc:
        raise requests.ConnectionError(f'{node.name}: no answer in {exc.timeout} s') from exc
    if done.returncode in (SSH_FAILED, COMMAND_NOT_FOUND):
        raise NodeUnreachable(f'{node.name}: {done.stderr.strip()[-200:]}')
    if done.returncode:
        raise requests.ConnectionError(f'{node.name}: exit {done.returncode}: {done.stderr.strip()[-200:]}')
    marked = [line[len(MARK):] for line in done.stdout.splitlines() if line.startswith(MARK)]
    try:
        return json.loads(marked[-1])
    except (IndexError, ValueError) as exc:
        raise ReplyLost(f'{node.name}: no readable reply in its output') from exc


def send_from(node: Node, url: str, params: dict, headers: dict, timeout: float) -> Reply:
    """One GET sent by ``node``, which ends itself before this side stops waiting."""
    lifetime = math.ceil(timeout) + ANSWER_GRACE_S
    body = _run_on(node, _GET, [url, params, headers, timeout, lifetime], lifetime)
    try:
        return Reply(body['status'], body['text'])
    except (KeyError, TypeError) as exc:
        raise ReplyLost(f'{node.name}: incomplete reply') from exc


def check_node(node: Node, url: str) -> str:
    """``ok`` when the node runs python3 and can open a connection to ``url``'s host; sends no HTTP request."""
    try:
        return str(_run_on(node, _CONNECT, url, 15))
    except (NodeUnreachable, ReplyLost, requests.ConnectionError) as exc:
        return str(exc)


class NodeState(BaseModel):
    last_used: datetime = datetime.min
    rest_until: datetime = datetime.min
    rate_limits: int = 0


class PoolState(BaseModel):
    """Saved before and after every request, so a restart never shortens a wait. ``blocked``: why
    everything stopped (a 401/403, or an answer nobody could read); a person has to look at it and delete the
    state file before anything is sent again."""
    next_request_at: datetime = datetime.min
    rate_limits: int = 0
    blocked: str = ''
    nodes: dict[str, NodeState] = {}


def _step(minutes: Sequence[float], count: int) -> timedelta:
    return timedelta(minutes=minutes[min(count, len(minutes)) - 1])


class NodePool:
    """A ``requests.Session`` stand-in for ``GdeltClient``: each ``get`` waits for the shared pace, then runs on
    the rested node used longest ago."""

    def __init__(self, nodes: Sequence[Node], state_path: Path | str, settings: IntelSettings, *,
                 until: datetime | None = None, send: Callable[..., Reply] = send_from,
                 clock: Callable[[], datetime] = utcnow, sleep: Callable[[float], None] = time.sleep,
                 spread: Callable[[float, float], float] = random.uniform):
        self._nodes = {n.name: n for n in nodes}
        self._path = Path(state_path).expanduser()
        self._spacing_s, self._cfg, self._until = settings.gdelt.min_interval_s, settings.replay, until
        self._send, self._clock, self._sleep, self._spread = send, clock, sleep, spread
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = open(self._path.with_suffix('.lock'), 'w', encoding='utf-8')
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._lock.close()
            raise PoolBusy(f'another fetch is using {self._path}') from exc
        self._state = PoolState.model_validate_json(self._path.read_text()) if self._path.exists() else PoolState()

    def close(self) -> None:
        self._lock.close()

    def get(self, url: str, *, params: dict, headers: dict, timeout: float) -> Reply:
        if self._state.blocked:
            raise GdeltBlocked(f'stopped earlier: {self._state.blocked}; see {self._path}')
        while self._nodes:
            node = self._next_node()
            self._reserve(node)
            try:
                reply = self._send(node, url, params, headers, timeout)
            except ReplyLost as exc:
                self._block(str(exc))
            except NodeUnreachable as exc:
                log.warning('node left out of this run: %s', exc)
                del self._nodes[node.name]
                continue
            finally:
                self._pause_all(self._spacing())
                self._save()
            self._record(node, reply)
            return reply
        raise GdeltBlocked('no node can be reached')

    def _of(self, node: Node) -> NodeState:
        return self._state.nodes.setdefault(node.name, NodeState())

    def _next_node(self) -> Node:
        """The node that may send first; among equals the one used longest ago."""
        earliest = max(self._clock(), self._state.next_request_at)
        node = min(self._nodes.values(), key=lambda n: (max(earliest, self._of(n).rest_until), self._of(n).last_used))
        at = max(earliest, self._of(node).rest_until)
        if self._until is not None and at > self._until:
            raise GdeltDeadlineExceeded(f'the next request may start at {at}, after {self._until}')
        wait = (at - self._clock()).total_seconds()
        if wait > 0:
            log.info('next request at %s UTC from %s', at, node.name)
            self._sleep(wait)
        return node

    def _reserve(self, node: Node) -> None:
        self._of(node).last_used = self._clock()
        self._pause_all(self._spacing())
        self._save()

    def _spacing(self) -> timedelta:
        return timedelta(seconds=self._spread(self._spacing_s, self._spacing_s * MAX_SPACING_STRETCH))

    def _block(self, reason: str) -> NoReturn:
        self._state.blocked = reason
        self._save()
        raise GdeltBlocked(reason)

    def _pause_all(self, pause: timedelta) -> None:
        self._state.next_request_at = max(self._state.next_request_at, self._clock() + pause)

    def _record(self, node: Node, reply: Reply) -> None:
        mine = self._of(node)
        if reply.status_code in BLOCKED_STATUSES:
            self._block(f'GDELT answered HTTP {reply.status_code} to {node.name}')
        if is_rate_limited(reply.status_code, reply.text):
            mine.rate_limits += 1
            self._state.rate_limits += 1
            mine.rest_until = self._clock() + _step(self._cfg.node_rest_minutes, mine.rate_limits)
            self._pause_all(_step(self._cfg.cool_off_minutes, self._state.rate_limits))
            log.warning('%s is rate limited; it rests until %s UTC', node.name, mine.rest_until)
        elif reply.status_code == requests.codes.ok:
            mine.rate_limits = self._state.rate_limits = 0
        self._save()

    def _save(self) -> None:
        draft = self._path.with_suffix('.draft')
        draft.write_text(self._state.model_dump_json(indent=1))
        os.replace(draft, self._path)
