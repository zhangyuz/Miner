"""The Discord slash commands (WP7.2): ``python -m intel.deliver.discord_bot``, one process in ``miner-intel``.

Commands are registered in the configured server only, and an interaction from anywhere else is refused. Changing
sources also needs the Manage Server permission. Without a token the process logs that and exits 0; a wrong
setting, a refused token or a server the bot may not enter exits 2; the container's loop then leaves it off.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable
from typing import Literal

import discord
from detonator import DISCORD_CONTENT_MAX_LEN, chunk_discord_content
from discord import app_commands
from discord.ext import tasks
from pymongo.database import Database

from intel.config import IntelSettings
from intel.deliver import discord_answers as answers
from intel.deliver.discord import DiscordConfig, plain
from intel.health import record_ok

log = logging.getLogger(__name__)

STAGE = 'discord_bot'
NOT_CONFIGURED = 0
BAD_CONFIGURATION = 2
Connect = Callable[[], tuple[Database, IntelSettings]]


def connect() -> tuple[Database, IntelSettings]:
    from intel.tasks._stage import settings_or_defaults, stage_db  # pylint: disable=import-outside-toplevel
    db = stage_db()
    return db, settings_or_defaults(db)


def record_heartbeat(db: Database) -> None:
    record_ok(db, STAGE)


def messages(text: str, limit: int) -> list[str]:
    """``text`` as at most ``limit`` Discord messages; the last one says so when it was cut."""
    chunks = chunk_discord_content(plain(text))
    if len(chunks) <= limit:
        return chunks
    note = '\n…（内容过长，已截短）'
    last = chunk_discord_content(chunks[limit - 1], DISCORD_CONTENT_MAX_LEN - len(note))[0]
    return [*chunks[:limit - 1], last + note]


class IntelBot(discord.Client):
    def __init__(self, config: DiscordConfig, connect: Connect = connect):
        super().__init__(intents=discord.Intents.none())
        self._config, self._connect = config, connect
        self._gateway_connected = False
        self.guild = discord.Object(id=config.guild_id)
        self.tree = app_commands.CommandTree(self)
        self._add_commands()

    async def setup_hook(self) -> None:
        await self.tree.sync(guild=self.guild)
        _, settings = await asyncio.to_thread(self._connect)
        self.heartbeat.change_interval(minutes=settings.discord.heartbeat_minutes)
        self.heartbeat.start()

    async def on_ready(self) -> None:
        self._gateway_connected = True

    async def on_resumed(self) -> None:
        self._gateway_connected = True

    async def on_disconnect(self) -> None:
        self._gateway_connected = False

    @tasks.loop(minutes=5)
    async def heartbeat(self) -> None:
        """``is_ready`` stays true while discord.py reconnects, so the connection is tracked by its events."""
        if not self._gateway_connected:
            return
        try:
            await asyncio.to_thread(lambda: record_heartbeat(self._connect()[0]))
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception('heartbeat not recorded')

    @heartbeat.before_loop
    async def _connected(self) -> None:
        await self.wait_until_ready()

    async def reply(self, interaction: discord.Interaction, answer: Callable[..., str], *args,
                    manager: bool = False) -> None:
        """Run ``answer(db, settings, *args)`` off the event loop and send its text."""
        if interaction.guild_id != self.guild.id or (manager and not interaction.permissions.manage_guild):
            await interaction.response.send_message('无权使用。', ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        try:
            texts = await asyncio.to_thread(self._answer, answer, args)
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception('command %s failed', getattr(answer, '__name__', answer))
            texts = ['查询失败，详情见日志。']
        for text in texts:
            await interaction.followup.send(text, allowed_mentions=discord.AllowedMentions.none(),
                                            suppress_embeds=True)

    def _answer(self, answer: Callable[..., str], args: tuple) -> list[str]:
        db, settings = self._connect()
        return messages(answer(db, settings, *args), settings.discord.max_messages)

    def _add_commands(self) -> None:
        command = self.tree.command

        @command(name='brief', description='最新简报', guild=self.guild)
        async def brief(interaction: discord.Interaction, kind: Literal['premarket', 'close'] | None = None):
            await self.reply(interaction, answers.brief, kind)

        @command(name='themes', description='当前主题：即将上涨、即将向下、活跃', guild=self.guild)
        async def themes(interaction: discord.Interaction):
            await self.reply(interaction, answers.themes)

        @command(name='theme', description='主题详情（名称、关键词或编号）', guild=self.guild)
        async def theme(interaction: discord.Interaction, name: str):
            await self.reply(interaction, answers.theme, name)

        @command(name='ticker', description='某只股票的相关情报', guild=self.guild)
        async def ticker(interaction: discord.Interaction, symbol: str):
            await self.reply(interaction, answers.ticker, symbol)

        @command(name='search', description='按关键词搜索最近的内容', guild=self.guild)
        async def search(interaction: discord.Interaction, query: str):
            await self.reply(interaction, answers.search, query)

        @command(name='calls', description='最近的判断和事后表现', guild=self.guild)
        async def calls(interaction: discord.Interaction):
            await self.reply(interaction, answers.calls)

        @command(name='source', description='添加来源，或修改快讯源标记与启用状态', guild=self.guild)
        @app_commands.default_permissions(manage_guild=True)
        async def source(interaction: discord.Interaction,
                         action: Literal['add', 'flag', 'unflag', 'enable', 'disable'],
                         kind: Literal['x', 'xlist', 'youtube', 'rss'], ident: str, url: str = ''):
            await self.reply(interaction, answers.source, action, kind, ident, url, manager=True)


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    try:
        config = DiscordConfig.from_env()
    except ValueError as exc:
        log.error('discord bot not started: %s', exc)
        return BAD_CONFIGURATION
    if config is None:
        log.info('discord bot not configured')
        return NOT_CONFIGURED
    try:
        IntelBot(config).run(config.token, log_handler=None)
    except (discord.LoginFailure, discord.Forbidden) as exc:
        log.error('discord bot refused: %s', exc)
        return BAD_CONFIGURATION
    return 1


if __name__ == '__main__':
    sys.exit(main())
