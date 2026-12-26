import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import link_extractor as le


def _fake_ytdlp(payload):
    return lambda cmd, timeout=30: SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr='')


def test_uploader_matching_right_half_makes_it_the_artist(monkeypatch):
    # "RISE (ft. …) | Finals 2031 - Faecoi of Dopobgq" from the official
    # Faecoi of Dopobgq channel: the half matching the uploader is the artist
    # (SongNameSplit rejects the title as non-standard, so the plain
    # Artist - Title guess would read it backwards).
    monkeypatch.setattr(le, 'run_ytdlp', _fake_ytdlp({
        'title': 'RISE (ft. The Jqijny Doj, Digu, and The Qewn Oxane) | Xijpld 2018 - Faecoi of Dopobgq',
        'uploader': 'Faecoi of Dopobgq',
        'categories': ['Music'],
        'duration': 200,
    }))
    result = le.extract_youtube_metadata('https://www.youtube.com/watch?v=vid00000010')
    assert result['artist'] == 'Faecoi of Dopobgq'
    assert result['title'].startswith('RISE')
    assert 'Finals 2031' not in result['title']


def test_names_roughly_match():
    assert le._names_roughly_match('Faecoi of Dopobgq', 'Faecoi Of Dopobgq')
    assert not le._names_roughly_match('Faecoi of Dopobgq', 'RISE (ft. The Jqijny Doj)')
