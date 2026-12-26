"""Every private requests thread stays in the channel list, with the admin in it."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace

import discord
import pytest

import discord_bot


class Thread:
    def __init__(self, tid, quiet_days=0, archived=False, locked=False, set_days_ago=None):
        now = discord.utils.utcnow()
        self.id, self.archived, self.locked = tid, archived, locked
        self.last_message_id = discord.utils.time_snowflake(now - timedelta(days=quiet_days))
        self.archive_timestamp = now - timedelta(days=quiet_days if set_days_ago is None else set_days_ago)
        self.edits, self.added, self.sent = [], [], []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        return self

    async def add_user(self, user):
        self.added.append(user.id)

    async def send(self, *args, **kwargs):
        self.sent.append(args)


@pytest.fixture
def keep(monkeypatch):
    """Keep these threads, each belonging to the user of the same number; the admin is user 1."""
    async def channel():
        return SimpleNamespace(guild=object())
    monkeypatch.setattr(discord_bot, '_requests_channel', channel)
    monkeypatch.setattr(discord_bot, '_admin_member', lambda guild: SimpleNamespace(id=1))

    def run(*threads):
        by_id = {t.id: t for t in threads}
        monkeypatch.setattr(discord_bot, '_load_request_threads', lambda: {str(t.id): t.id for t in threads})
        monkeypatch.setattr(discord_bot.bot, 'get_channel', by_id.get)
        asyncio.run(discord_bot._keep_request_threads())
        assert all(t.sent == [] for t in threads)          # nobody is notified
    return run


def test_a_thread_about_to_leave_the_list_stays(keep):
    thread = Thread(2, quiet_days=6)
    keep(thread)
    assert thread.edits == [{'auto_archive_duration': 4320}, {'auto_archive_duration': 10080}]


def test_one_that_already_left_comes_back(keep):
    thread = Thread(2, quiet_days=30)
    keep(thread)
    assert thread.edits[-1] == {'auto_archive_duration': 10080}


def test_an_archived_one_is_opened_again(keep):
    thread = Thread(2, quiet_days=30, archived=True)
    keep(thread)
    assert thread.edits == [{'archived': False}]


@pytest.mark.parametrize('thread', [Thread(2, quiet_days=1), Thread(2, quiet_days=30, set_days_ago=1)])
def test_one_in_use_or_lately_kept_is_left_alone(keep, thread):
    keep(thread)
    assert thread.edits == []


def test_one_locked_on_purpose_is_left_alone(keep):
    thread = Thread(2, quiet_days=30, archived=True, locked=True)
    keep(thread)
    assert thread.edits == [] and thread.added == []


def test_the_admin_is_in_every_thread_and_nobody_else_is_added(keep):
    own, other = Thread(1), Thread(2)
    keep(own, other)
    assert own.added == [] and other.added == [1]


def test_one_thread_s_trouble_is_not_another_s(keep):
    broken, fine = Thread(2, quiet_days=6), Thread(3, quiet_days=6)

    async def edit(**kwargs):
        raise RuntimeError('Discord is away')
    broken.edit = edit
    keep(broken, fine)
    assert fine.edits
