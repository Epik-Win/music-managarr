"""The bot's slash commands: all registered, and each answered in time.

Discord drops a command the bot hasn't answered (or deferred) within three
seconds, and the user sees "the application did not respond"."""
import asyncio
from types import SimpleNamespace

import discord_bot


def test_every_command_is_registered():
    names = {c.name for c in discord_bot.bot.tree.get_commands()}
    assert names == {'request', 'ai_playlist', 'pins', 'library_status', 'one_star_delete', 'clean_library', 'follow_playlist', 'unfollow_playlist'}


def test_library_status_answers_before_counting_the_library(monkeypatch):
    events, sent = [], []

    class Response:
        async def defer(self, **kw):
            events.append('defer')

        async def send_message(self, *a, **kw):
            events.append('send')

    class Followup:
        async def send(self, *a, **kw):
            events.append('followup')
            sent.append(kw)

    def count(user):
        events.append('count')
        return 3, 120, 1

    async def refresh(user):
        events.append('refresh')

    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING', {'alice_d': 'alice'})
    monkeypatch.setattr(discord_bot, 'count_user_tracks', count)
    monkeypatch.setattr(discord_bot, 'refresh_plex_library', refresh)
    monkeypatch.setattr(discord_bot, 'get_recent_requests', lambda user, limit=3: [])
    interaction = SimpleNamespace(user=SimpleNamespace(name='alice_d'), response=Response(), followup=Followup())

    async def run():
        await discord_bot.library_status.callback(interaction)
        await asyncio.sleep(0)                       # the refresh runs after the answer
    asyncio.run(run())

    assert events[:3] == ['defer', 'count', 'followup'] and 'refresh' in events
    fields = {f.name: f.value for f in sent[0]['embed'].fields}
    assert fields['🆕 On probation'] == '3' and fields['🎵 Total Tracks'] == '120' and sent[0]['ephemeral']
