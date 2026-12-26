"""Every playlist MusicAI makes says what it is, in its description."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import playlist_info as pi


class Playlist(SimpleNamespace):
    playlistType, smart = 'audio', False

    def editSummary(self, text):
        self.summary = text


def test_every_kind_of_playlist_has_its_words():
    for title in ('Trending Now for You', 'You Might Like', 'Picked for You', 'Soon to go', 'Fix Metadata',
                  'Manual Fix', 'Delete'):
        assert pi.text_for(title)
    assert '"calm piano"' in pi.text_for('AI: calm piano')
    assert 'Spotify playlist' in pi.text_for('Road Trip', 'https://open.spotify.com/playlist/x')
    assert pi.text_for('Road Trip') is None and pi.text_for('AI: ') is None


def test_names_set_in_the_configuration_count(monkeypatch):
    monkeypatch.setenv('SIMILAR_PLAYLIST_NAME', 'For Your Ears')
    assert pi.text_for('For Your Ears') == pi.TEXTS['similar']


def test_only_an_empty_or_musicai_description_is_written():
    new, old, own = Playlist(title='You Might Like', summary=''), \
        Playlist(title='You Might Like', summary=pi.MARK + 'Older words.'), \
        Playlist(title='You Might Like', summary='my evening songs')
    assert pi.describe(new) and pi.describe(old) and not pi.describe(own)
    assert new.summary == old.summary == pi.MARK + pi.TEXTS['similar'] and own.summary == 'my evening songs'
    assert not pi.describe(new)                                   # already right: nothing to write
    unmarked = Playlist(title='Picked for You', summary="Songs here you haven't heard yet, as before.")
    assert pi.describe(unmarked) and unmarked.summary.startswith(pi.MARK)


def test_a_user_s_playlists_are_looked_over(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    (tmp_path / 'discord_requests.json').write_text(json.dumps({'Ann': [
        {'title': 'Harbor', 'playlist': 'Road Trip', 'url': 'https://www.youtube.com/playlist?list=x'}]}))
    lists = [Playlist(title='Road Trip', summary=''), Playlist(title='Mine', summary=''),
             Playlist(title='AI: rainy day', summary=''), Playlist(title='Fix Metadata', summary='', smart=True)]
    assert pi.describe_all(SimpleNamespace(playlists=lambda: lists), 'ann') == 2
    assert 'YouTube playlist' in lists[0].summary and lists[1].summary == '' and '"rainy day"' in lists[2].summary
