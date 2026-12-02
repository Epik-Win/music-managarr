import re
import asyncio
from pathlib import Path
import json
import os
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

# Avoid requiring optional runtime dependencies during fast unit tests.
if 'plexapi' not in sys.modules:
    plexapi = types.ModuleType('plexapi')
    sys.modules['plexapi'] = plexapi
else:
    plexapi = sys.modules['plexapi']

plexapi_server = types.ModuleType('plexapi.server')
plexapi_server.PlexServer = type('PlexServer', (), {})
sys.modules['plexapi.server'] = plexapi_server
setattr(plexapi, 'server', plexapi_server)

if 'numpy' not in sys.modules:
    numpy = types.ModuleType('numpy')
    numpy.array = lambda *args, **kwargs: args[0]
    numpy.mean = lambda x: sum(x) / len(x) if x else 0
    sys.modules['numpy'] = numpy

if 'flask' not in sys.modules:
    flask_stub = types.ModuleType('flask')

    class _FakeFlask:
        def __init__(self, *args, **kwargs):
            self.secret_key = ''

        def route(self, *args, **kwargs):
            def decorator(func):
                return func
            return decorator

    flask_stub.Flask = _FakeFlask
    flask_stub.request = types.SimpleNamespace(
        args={},
        form={},
        method='GET',
    )
    flask_stub.jsonify = lambda *args, **kwargs: {}
    flask_stub.redirect = lambda *args, **kwargs: ''
    flask_stub.url_for = lambda *args, **kwargs: ''
    flask_stub.session = {}
    flask_stub.render_template_string = lambda *args, **kwargs: ''
    sys.modules['flask'] = flask_stub

for module_name in ['sklearn', 'sklearn.preprocessing', 'sklearn.preprocessing.StandardScaler', 'sklearn.neighbors', 'sklearn.neighbors.NearestNeighbors']:
    if module_name not in sys.modules:
        sys.modules[module_name] = types.ModuleType(module_name)

# Provide minimal classes for sklearn dependencies
if 'sklearn.preprocessing' not in sys.modules:
    sys.modules['sklearn.preprocessing'] = types.ModuleType('sklearn.preprocessing')
if 'sklearn.neighbors' not in sys.modules:
    sys.modules['sklearn.neighbors'] = types.ModuleType('sklearn.neighbors')
setattr(sys.modules['sklearn.preprocessing'], 'StandardScaler', type('StandardScaler', (), {'fit_transform': lambda self, x: x}))
setattr(sys.modules['sklearn.neighbors'], 'NearestNeighbors', type('NearestNeighbors', (), {'fit': lambda self, x: None, 'kneighbors': lambda self, x, n_neighbors=1: ([], [])}))
import discord_bot
import entrypoint
import arl_server
import downloader_manager
import downloader



def test_load_wizarr_mapping_file_orders_admin_first(tmp_path, monkeypatch):
    # The file is {discord: plex}; the admin override moves that entry first.
    mapping_file = tmp_path / "plex_invite_targets.json"
    mapping_file.write_text(json.dumps({
        "bob_d": "bob",
        "alice_d": "alice",
        "carol.": "carol",
        "dave_d": "dave",
    }))

    monkeypatch.setenv('WIZARR_MAPPING_FILE', str(mapping_file))
    monkeypatch.setenv('DISCORD_TO_PLEX_MAPPING_ADMIN', 'alice_d:alice')

    manager = entrypoint.MultiUserManager()
    loaded = manager._load_wizarr_mapping_file()

    assert list(loaded.items()) == [
        ('alice_d', 'alice'),
        ('bob_d', 'bob'),
        ('carol.', 'carol'),
        ('dave_d', 'dave'),
    ]


def test_discord_bot_load_mapping_file_rejects_unknown_admin(tmp_path, monkeypatch):
    mapping_file = tmp_path / "plex_invite_targets.json"
    mapping_file.write_text(json.dumps({"alice_d": "alice"}))
    monkeypatch.setenv('DISCORD_TO_PLEX_MAPPING_ADMIN', 'nobody:nobody')
    assert discord_bot._load_mapping_from_file(str(mapping_file)) is None


def test_discord_bot_load_mapping_file_lowercases_discord_handles(tmp_path, monkeypatch):
    mapping_file = tmp_path / "plex_invite_targets.json"
    mapping_file.write_text(json.dumps({"Alice_D": "alice"}))
    monkeypatch.setenv('DISCORD_TO_PLEX_MAPPING_ADMIN', '')
    assert discord_bot._load_mapping_from_file(str(mapping_file)) == {'alice_d': 'alice'}


def test_discord_bot_load_mapping_file_accepts_explicit_discord_to_plex_admin_override(tmp_path, monkeypatch):
    mapping_file = tmp_path / "plex_invite_targets.json"
    mapping_file.write_text(json.dumps({
        "bob_d": "bob",
        "alice_d": "alice",
        "carol.": "carol",
        "dave_d": "dave",
    }))

    monkeypatch.setenv('DISCORD_TO_PLEX_MAPPING_ADMIN', 'alice_d:alice')
    loaded = discord_bot._load_mapping_from_file(str(mapping_file))

    assert loaded == {
        'bob_d': 'bob',
        'alice_d': 'alice',
        'carol.': 'carol',
        'dave_d': 'dave',
    }


def test_discord_bot_load_mapping_file_accepts_single_value_admin_override(tmp_path, monkeypatch):
    mapping_file = tmp_path / "plex_invite_targets.json"
    mapping_file.write_text(json.dumps({
        "bob_d": "bob",
        "alice_d": "alice",
        "carol.": "carol",
        "dave_d": "dave",
    }))

    monkeypatch.setenv('DISCORD_TO_PLEX_MAPPING_ADMIN', 'alice_d')
    loaded = discord_bot._load_mapping_from_file(str(mapping_file))

    assert loaded == {
        'bob_d': 'bob',
        'alice_d': 'alice',
        'carol.': 'carol',
        'dave_d': 'dave',
    }


def test_cycle_user_keys_normalize_to_plex_usernames(monkeypatch):
    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING', {
        'alice_d': 'alice',
        'bob_d': 'bob',
        'dave_d': 'dave',
    })

    assert discord_bot._canonical_cycle_user('alice_d') == 'alice'
    assert discord_bot._canonical_cycle_user('bob_d') == 'bob'
    assert discord_bot._canonical_cycle_user('alice') == 'alice'
    assert discord_bot._canonical_cycle_user('dave') == 'dave'


def test_resolve_admin_discord_handle_returns_admin_member(monkeypatch):
    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING_ADMIN', 'alice:alice_d')
    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING', {
        'alice_d': 'alice',
        'bob_d': 'bob',
    })

    assert discord_bot._resolve_admin_discord_handle() == 'alice_d'


def test_send_private_admin_message_uses_dm(monkeypatch):
    class FakeMember:
        def __init__(self, name):
            self.name = name
            self.display_name = name
            self.sent_messages = []

        async def send(self, *args, **kwargs):
            self.sent_messages.append((args, kwargs))
            return None

    member = FakeMember('alice_d')

    class FakeGuild:
        def __init__(self, member):
            self.members = [member]

        def get_member_named(self, name):
            if self.members[0].name == name:
                return self.members[0]
            return None

    class FakeBot:
        def __init__(self, guild):
            self.guilds = [guild]

    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING_ADMIN', 'alice:alice_d')
    monkeypatch.setattr(discord_bot, 'DISCORD_TO_PLEX_MAPPING', {'alice_d': 'alice'})
    monkeypatch.setattr(discord_bot, 'bot', FakeBot(FakeGuild(member)))

    async def run_check():
        sent = await discord_bot._send_private_admin_message('hello world')
        assert sent is True
        assert member.sent_messages

    asyncio.run(run_check())


def test_process_discord_requests_handles_music_request_types(tmp_path, monkeypatch):
    import app

    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    req_file = data_dir / 'discord_requests.json'
    req_file.write_text(json.dumps({
        'alice': [{
            'artist': 'NOFUHFOEC',
            'title': 'VUGAWES LA WOIVI A LA ZOIROF',
            'type': 'music_request_youtube',
            'status': 'pending',
        }]
    }))

    # Set DATA_DIR environment variable so process_discord_requests finds the file
    monkeypatch.setenv('DATA_DIR', str(data_dir))
    monkeypatch.setattr(app, '__file__', str(tmp_path / 'app.py'))
    monkeypatch.setattr(app, 'check_if_track_exists', lambda *args, **kwargs: (False, None, None))

    analyzer = object.__new__(app.MusicAIAnalyzer)
    analyzer.download_recommended_music = lambda *args, **kwargs: [{'artist': 'NOFUHFOEC', 'title': 'VUGAWES LA WOIVI A LA ZOIROF'}]

    processed = analyzer.process_discord_requests()

    assert processed == 1
    with open(req_file, 'r') as fh:
        updated = json.load(fh)
    assert updated['alice'][0]['status'] == 'completed'


def test_try_immediate_download_uses_per_user_target_dir(monkeypatch):
    captured = {}

    class FakeLock:
        async def async_acquire(self, timeout=30):
            return True

        def release(self):
            return None

    class FakeDownloader:
        def download_track(self, *args, **kwargs):
            captured['args'] = args
            return {'success': True, 'download_tool': 'test', 'metadata': {'source': 'direct'}}

    monkeypatch.setattr(discord_bot, 'PROCESS_ROLE', 'discord_bot')
    monkeypatch.setattr(discord_bot, 'CYCLE_RUNNING', False)
    monkeypatch.setattr(discord_bot, '_any_cycle_running_file', lambda: False)
    monkeypatch.setattr(discord_bot, 'get_downloader_lock', lambda: FakeLock())
    monkeypatch.setattr(discord_bot, 'get_downloader', lambda: FakeDownloader())
    monkeypatch.setattr(discord_bot, 'refresh_plex_library', lambda *args, **kwargs: None)
    monkeypatch.setattr(discord_bot, 'infer_plex_user_index', lambda user: 3)
    monkeypatch.setattr(discord_bot, 'get_user_albums_dir', lambda user: f'/music/users/{user}/albums')

    result = asyncio.run(discord_bot.try_immediate_download(
        'alice', 'NOFUHFOEC', 'VUGAWES LA WOIVI A LA ZOIROF', 'Album', 'https://example.com/track', 'youtube'
    ))

    assert result[0] is True
    assert captured['args'][5] == 'alice'
    assert captured['args'][6] == '/music/users/alice/albums'
    assert captured['args'][7] == 3


def test_startup_cycles_are_disabled_when_flag_is_false(monkeypatch):
    monkeypatch.setenv('CYCLE_ON_STARTUP', 'false')
    manager = entrypoint.MultiUserManager()
    assert manager.startup_cycles_enabled() is False


def test_write_arl_persists_project_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / '.env'
    env_file.write_text('DEEZER_ARL=oldtoken\nOTHER=value\n')

    monkeypatch.setattr('arl_server.PROJECT_ENV_FILE', env_file)
    monkeypatch.setattr('arl_server.ARL_CONFIG_FILE', tmp_path / 'deemix.arl')
    monkeypatch.setattr('arl_server.ARL_REFRESH_NONCE', str(tmp_path / 'arl_refresh.nonce'))
    monkeypatch.setattr('arl_server.DATA_DIR', str(tmp_path))

    ok = arl_server.write_arl('newtoken_123456')

    assert ok is True
    assert (tmp_path / 'deemix.arl').read_text() == 'newtoken_123456'
    assert 'DEEZER_ARL=newtoken_123456' in env_file.read_text()
    assert os.environ.get('DEEZER_ARL') == 'newtoken_123456'


def test_download_track_halts_when_arl_is_stale(monkeypatch):
    dl = downloader.Downloader(analyzer=None)

    monkeypatch.setattr(dl, '_ensure_vpn', lambda: None)
    monkeypatch.setattr(dl, '_resolve_effective_download_metadata', lambda **kwargs: {'artist': 'NOFUHFOEC', 'title': 'VUGAWES LA WOIVI A LA ZOIROF', 'album': 'Vugawes la woivi à la zoirof'})
    monkeypatch.setattr(dl, 'get_metadata_from_sources', lambda *args, **kwargs: {'album': 'Vugawes la woivi à la zoirof'})
    monkeypatch.setattr(dl, '_find_existing_track', lambda *args, **kwargs: None)
    monkeypatch.setattr(dl, '_is_track_blacklisted', lambda *args, **kwargs: False)
    monkeypatch.setattr(dl, 'check_download_tools', lambda: {'deemix': True, 'soundcloud': True, 'yt-dlp': True})
    monkeypatch.setattr(downloader_manager, 'is_arl_stale', lambda: True)
    monkeypatch.setattr(downloader_manager, 'wait_for_arl_refresh', lambda *args, **kwargs: False)

    attempted = {'soundcloud': 0, 'yt_dlp': 0}

    def mark_soundcloud(*args, **kwargs):
        attempted['soundcloud'] += 1
        return False, None

    def mark_yt_dlp(*args, **kwargs):
        attempted['yt_dlp'] += 1
        return False, None

    monkeypatch.setattr(dl, '_download_with_soundcloud', mark_soundcloud)
    monkeypatch.setattr(dl, '_download_with_yt_dlp', mark_yt_dlp)

    result = dl.download_track(
        artist='NOFUHFOEC',
        title='VUGAWES LA WOIVI A LA ZOIROF',
        album='Vugawes la woivi à la zoirof',
        target_dir='/tmp/music',
        plex_user='alice',
        request_type='music_request_youtube',
    )

    assert result['success'] is False
    assert 'ARL' in (result['error'] or '')
    assert attempted == {'soundcloud': 0, 'yt_dlp': 0}


def test_arl_health_snapshot_reports_sync_state(tmp_path, monkeypatch):
    project_env = tmp_path / '.env'
    project_env.write_text('DEEZER_ARL=project-token\nOTHER=value\n')

    deemix_dir = tmp_path / '.config' / 'deemix'
    deemix_dir.mkdir(parents=True)
    deemix_file = deemix_dir / '.arl'
    deemix_file.write_text('deemix-token')

    monkeypatch.setenv('DEEZER_ARL', 'project-token')
    monkeypatch.setenv('PROJECT_ENV_FILE', str(project_env))
    monkeypatch.setattr('downloader_manager.Path.home', lambda: tmp_path)
    monkeypatch.setattr('downloader_manager._DATA_DIR', str(tmp_path))
    monkeypatch.setattr('downloader_manager._ARL_STALE_FLAG', str(tmp_path / 'arl_stale.flag'))

    snapshot = downloader_manager.get_arl_health_snapshot(str(project_env))

    assert snapshot['env_matches_project'] is True
    assert snapshot['env_matches_file'] is False
    assert snapshot['project_env_set'] is True
    assert snapshot['file_set'] is True
    assert snapshot['stale'] is False


def test_should_skip_cycle_when_insufficient_activity():
    from app import _should_skip_cycle

    skip, reason = _should_skip_cycle([], 0.0)
    assert skip is True
    assert reason == 'No Plex tracks available'

    # Zero user-specific activity (no plays, skips, personal ratings, or recent listening)
    sample_tracks = [{'features': {'view_count': 0, 'rating': 0, 'skip_count': 0, 'last_played': 0}} for _ in range(100)]
    skip, reason = _should_skip_cycle(sample_tracks, 0.4)
    assert skip is True
    assert 'No Plex listening activity' in reason

    skip, reason = _should_skip_cycle(sample_tracks, 0.6)
    assert skip is True
    assert 'No Plex listening activity' in reason

    # Album rating alone is NOT user-specific activity, so this should SKIP
    album_rated_tracks = [
        {'features': {'view_count': 0, 'rating': 0, 'skip_count': 0, 'last_played': 0, 'album_rating': 5}},
        {'features': {'view_count': 0, 'rating': 0, 'skip_count': 0, 'last_played': 0, 'album_rating': 4}},
    ]
    skip, reason = _should_skip_cycle(album_rated_tracks, 0.6)
    assert skip is True
    assert 'No Plex listening activity' in reason

    # Recent Plex listening activity means DO NOT SKIP.
    import time
    active_tracks = [
        {'features': {'view_count': 1, 'rating': 0, 'skip_count': 0, 'last_played': int(time.time()), 'album_rating': 1}},
        {'features': {'view_count': 0, 'rating': 0, 'skip_count': 0, 'last_played': 0, 'album_rating': None}},
    ]
    skip, reason = _should_skip_cycle(active_tracks, 0.6)
    assert skip is False
    assert reason == ''


def test_main_cycle_once_exits_immediately_for_skipped_user(monkeypatch):
    import app

    removed = []

    class DummyAnalyzer:
        def __init__(self):
            pass

        def analyze_all_tracks(self):
            return []

        def remove_cycle_playlists(self, kinds=None):
            removed.append(True)

        def calculate_preference_confidence(self, analyzed_tracks):
            return 0.0

    def fail_sleep(_seconds):
        raise AssertionError('cycle-once skipped user should not sleep for SCAN_INTERVAL')

    monkeypatch.setattr(app, 'MusicAIAnalyzer', DummyAnalyzer)
    monkeypatch.setattr(app, '_should_skip_cycle', lambda *args, **kwargs: (True, 'No Plex listening activity'))
    monkeypatch.setattr(app, 'discord_bot', None)
    monkeypatch.setattr(app.time, 'sleep', fail_sleep)

    result = app.main(run_once=True)
    assert result == 0
    assert removed == [True]                 # no cycle: no stale cycle playlists


def test_get_user_environment_uses_plex_name_for_app_user_label():
    manager = entrypoint.MultiUserManager()
    manager.user_paths = ['/tmp/music-user']
    manager.user_names = ['alice']
    manager.plex_usernames = ['alice']
    manager.discord_usernames = ['alice_d']
    manager.plex_sections = ['Music']
    manager.admin_plex_username = 'alice_d'

    env = manager.get_user_environment(0)

    assert env['APP_USER_NAME'] == 'alice'
    assert env['PLEX_USERNAME'] == 'alice'
    assert 'DISCORD_USERNAME' not in env


def test_build_worker_plan_uses_admin_first_order(tmp_path, monkeypatch):
    mapping_file = tmp_path / "plex_invite_targets.json"
    mapping_file.write_text(json.dumps({
        "bob": "bob_d",
        "alice": "alice_d",
        "carol": "carol.",
    }))

    monkeypatch.setenv('WIZARR_MAPPING_FILE', str(mapping_file))
    monkeypatch.setenv('DISCORD_TO_PLEX_MAPPING_ADMIN', 'alice:alice_d')

    manager = entrypoint.MultiUserManager()
    plan = manager.build_worker_plan()

    assert [item['plex_username'] for item in plan] == ['alice_d', 'bob_d', 'carol.']
    assert [item['discord_username'] for item in plan] == ['alice', 'bob', 'carol']


def test_initial_schedule_survives_restart_and_resumes(tmp_path, monkeypatch):
    import cycle_schedule
    import entrypoint
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('CYCLE_ON_STARTUP', 'false')
    manager = entrypoint.MultiUserManager()

    # First start: the due time is fixed on disk, not just in memory.
    due_at, done = manager._initial_schedule(3600)
    assert done == [] and due_at > cycle_schedule.now()
    # Restart before it is due: same due time, no new cycle.
    assert manager._initial_schedule(3600) == (due_at, [])

    # Restart in the middle of a pass: resume with the remaining users.
    cycle_schedule.begin_pass()
    cycle_schedule.mark_user_done('alice')
    resume_at, done = manager._initial_schedule(3600)
    assert done == ['alice'] and resume_at <= cycle_schedule.now()

    # After the pass finishes, the next one is a full interval away.
    cycle_schedule.finish_pass(3600)
    due_at, done = manager._initial_schedule(3600)
    assert done == [] and due_at > cycle_schedule.now()


def test_initial_schedule_runs_immediately_when_startup_cycles_enabled(tmp_path, monkeypatch):
    import cycle_schedule
    import entrypoint
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('CYCLE_ON_STARTUP', 'true')
    manager = entrypoint.MultiUserManager()
    due_at, done = manager._initial_schedule(3600)
    assert done == [] and due_at <= cycle_schedule.now()
