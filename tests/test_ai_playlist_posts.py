"""AI playlists made for everyone stay in the requests channel, and only their
creator or the admin deletes them, from Discord and everyone's Plex."""
import asyncio
from types import SimpleNamespace

import pytest

import ai_playlist_posts as posts


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    return tmp_path


class Server:
    def __init__(self, titles, fail=False):
        self.titles, self.fail = list(titles), fail

    def playlists(self):
        if self.fail:
            raise ConnectionError('Plex unreachable')
        return [SimpleNamespace(title=t, delete=lambda t=t: self.titles.remove(t)) for t in self.titles]


def test_a_post_is_written_down_found_by_title_and_forgotten():
    posts.add(11, 'AI: Christmas', 5, 100, 'ann', ['ann', 'bob'])
    posts.add(12, 'AI: Christmas', 6, 100, 'ann', ['ann'])
    assert posts.get(11)['owners'] == ['ann', 'bob'] and posts.message_ids() == {11, 12}
    assert posts.same_title('AI: Christmas', 5) == [11]
    assert posts.remove(11)['title'] == 'AI: Christmas' and posts.remove(11) is None
    assert posts.message_ids() == {12}


def test_only_the_creator_or_the_admin_may_delete():
    record = {'creator_id': 100}
    assert posts.may_delete(record, 100, False)
    assert posts.may_delete(record, 200, True)
    assert not posts.may_delete(record, 200, False)


def test_deleting_takes_the_playlist_from_every_owner_who_can_be_reached():
    ann, bob = Server(['AI: Christmas', 'Road trip']), Server(['AI: Christmas'])
    gone = posts.delete_copies({'ann': ann, 'bob': bob, 'cy': None, 'dee': Server([], fail=True)}, 'AI: Christmas')
    assert gone == ['ann', 'bob'] and ann.titles == ['Road trip'] and bob.titles == []


def test_a_post_goes_only_once_nobody_has_the_playlist():
    assert posts.anyone_has({'ann': Server([]), 'bob': Server(['AI: Christmas'])}, 'AI: Christmas') is True
    assert posts.anyone_has({'ann': Server([]), 'bob': Server(['Other'])}, 'AI: Christmas') is False
    # Plex unreachable is not "nobody has it".
    assert posts.anyone_has({'ann': Server([], fail=True), 'bob': None}, 'AI: Christmas') is None


def test_the_channels_tidying_leaves_the_posts(monkeypatch):
    import discord_bot
    posts.add(42, 'AI: Christmas', 5, 100, 'ann', ['ann'])
    seen = {}

    async def purge(limit=None, check=None, bulk=True, reason=None):
        seen['kept'] = [m for m in (1, 7, 42) if not check(SimpleNamespace(id=m))]
        return []

    channel = SimpleNamespace(purge=purge, name='requests')

    async def requests_channel():
        return channel
    monkeypatch.setattr(discord_bot, '_requests_channel', requests_channel)
    monkeypatch.setattr(discord_bot, '_CYCLE_STATUS_MESSAGE', SimpleNamespace(id=7))
    asyncio.run(discord_bot._tidy_requests_channel())
    assert seen['kept'] == [7, 42]          # the status message and the AI playlist's post
