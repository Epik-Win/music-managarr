"""What comes from outside is not taken at its word: names people choose,
links, tags, and passphrases everybody knows."""
import os
from types import SimpleNamespace as NS

import pytest

import discord_bot
import downloader
import link_extractor
import naming
import users


def _guild(*members):
    return NS(members=list(members), get_member=lambda i: next((m for m in members if m.id == i), None))


def _member(number, name, shown):
    return NS(id=number, name=name, display_name=shown, nick=shown, global_name=shown)


def test_nobody_becomes_the_admin_by_taking_their_name(monkeypatch):
    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING', {'sora': 'soravale'})
    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING_ADMIN', 'sora:soravale')
    impostor, admin = _member(1, 'other', 'Sora'), _member(2, 'sora', 'Someone')
    assert discord_bot._admin_member(_guild(impostor)) is None
    assert discord_bot._admin_member(_guild(impostor, admin)) is admin


def test_members_are_found_by_username_or_id_only():
    ann, ben = _member(10, 'ann', 'ben'), _member(11, 'ben', 'x')
    guild = _guild(ann, ben)
    assert discord_bot._member_by_account(guild, 'BEN') is ben
    assert discord_bot._member_by_account(guild, '10') is ann
    assert discord_bot._member_by_account(guild, 'x') is None
    assert discord_bot._member_by_account(guild, '') is None


@pytest.mark.parametrize('link, site', [
    ('https://www.youtube.com/watch?v=vid00000001', 'youtube'), ('https://youtu.be/vid00000001', 'youtube'),
    ('https://vm.tiktok.com/abc/', 'tiktok'), ('https://open.spotify.com/track/x', 'spotify'),
    ('http://127.0.0.1/?u=youtube.com', None), ('https://youtube.com.example.net/watch?v=vid00000001', None),
    ('https://notyoutube.com/', None), ('https://youtube.com@example.net/', None), ('https://tiktok.com:8443/', None),
    ('file:///tiktok.com', None), ('https://example.net/#instagram.com', None), ('https://[broken', None), ('', None)])
def test_a_link_belongs_to_a_site_by_its_host(link, site):
    assert link_extractor.link_site(link) == site


def test_a_youtube_link_is_always_rebuilt_from_its_video():
    assert link_extractor.normalize_youtube_url('https://m.youtube.com/watch?x=1&v=vid00000001&y=--exec') == \
        'https://www.youtube.com/watch?v=vid00000001'
    assert link_extractor.normalize_youtube_url('http://10.0.0.5/watch?v=vid00000001&youtube.com') is None


def test_redirects_are_followed_only_on_the_same_site(monkeypatch):
    asked = []

    def get(url, headers=None, timeout=None, allow_redirects=True):
        asked.append(url)
        assert allow_redirects is False
        onward = {'https://vm.tiktok.com/a': 'https://www.tiktok.com/@x/video/1', 'https://vm.tiktok.com/b': 'http://10.0.0.5/'}
        if url in onward:
            return NS(status_code=302, headers={'Location': onward[url]}, text='')
        return NS(status_code=200, headers={}, text='page', url=url)
    monkeypatch.setattr(link_extractor.requests, 'get', get)
    assert link_extractor._get_from('tiktok', 'https://vm.tiktok.com/a', {}).text == 'page'
    with pytest.raises(ValueError):
        link_extractor._get_from('tiktok', 'https://vm.tiktok.com/b', {})
    assert 'http://10.0.0.5/' not in asked


def test_a_plex_user_is_matched_exactly():
    sora = NS(username='soravale', email='sora@example.com', title='kim')
    other = NS(username='soravale2', email='', title='soravale2')
    child = NS(username='', email='', title='Kim')
    everyone = [other, sora, child, None]
    assert users.plex_user_named('SoraVale', everyone) is sora
    assert users.plex_user_named('sora@example.com', everyone) is sora
    assert users.plex_user_named('soraval', everyone) is None
    assert users.plex_user_named('kim', everyone) is child         # an account's title proves nothing
    assert users.plex_user_named('soravale', [sora, NS(username='soravale', email='', title='')]) is None


def test_the_paste_form_takes_no_passphrase_everybody_knows(monkeypatch):
    import arl_server
    saved = []
    monkeypatch.setattr(arl_server, 'write_arl', lambda arl: saved.append(arl) or True)
    monkeypatch.setattr(arl_server, 'render_template_string', lambda *a, **k: 'page')
    arl_server._wrong_tries.clear()
    client = arl_server.app.test_client()
    send = lambda word: client.post('/submit-arl', data={'secret': word, 'arl': 'a' * 192})
    monkeypatch.setattr(arl_server, 'SECRET', '')
    send(''), send('musicai')
    assert saved == []
    monkeypatch.setattr(arl_server, 'SECRET', 'words of my own')
    send('words of my own')
    assert len(saved) == 1
    for _ in range(arl_server.WRONG_TRIES):
        send('wrong')
    send('words of my own')
    assert len(saved) == 1                                         # too many wrong tries: nobody for a while
    arl_server._wrong_tries.clear()


def test_the_lidarr_key_is_not_in_the_address(monkeypatch):
    seen = {}

    def get(url, params=None, timeout=None, headers=None):
        seen.update(url=url, params=params, headers=headers)
        return NS(status_code=200, json=lambda: [], text='')
    monkeypatch.setattr(downloader.requests, 'get', get)
    downloader.LidarrClient('http://lidarr:8686', 'the-key')._request('/api/v1/album', params={'a': 1})
    assert 'the-key' not in seen['url'] + str(seen['params']) and seen['headers']['X-Api-Key'] == 'the-key'


@pytest.mark.parametrize('name, folder', [('..', 'Unknown'), ('.', 'Unknown'), ('', 'Unknown'), (' .. ', 'Unknown'),
                                          ('../x', '.._x'), ('M.I.A.', 'M.I.A.'), ('...', '...'), ('a/b', 'a_b')])
def test_a_folder_name_is_one_folder(name, folder):
    assert naming.one_folder(name) == folder


def test_names_from_tags_stay_inside_the_library(tmp_path):
    import album_artist_merger
    import app
    import fix_metadata
    assert naming.is_inside(str(tmp_path / 'a' / 'b'), str(tmp_path)) and not naming.is_inside(str(tmp_path / '..'), str(tmp_path))
    for clean in (fix_metadata._sanitize_filename, album_artist_merger._sanitize_dirname, app.sanitize_filename):
        assert clean('..') == 'Unknown' and os.sep not in clean('../../etc')
