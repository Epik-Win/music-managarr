"""The local AI renews Deezer's ARL: the model drives a browser through the
MCP gateway, the code reads the ARL from the session, checks it and saves it."""
import asyncio
import json
import logging

import pytest

import arl_auto
import discord_bot

EMAIL, PASSWORD, ARL = 'listener@example.com', 'correct horse battery', 'a' * 192


class FakeGateway(arl_auto.Gateway):
    """The browser, the vault and the model, scripted."""

    def __init__(self, replies=(), signed_in=False, checks=0):
        self.tools = {}
        self.replies = list(replies)
        self.signed_in = signed_in
        self.checks = checks           # snapshots that still show the security check
        self.page = 'about:blank'
        self.calls = []
        self.chats = 0

    def load_tools(self):
        self.tools = {name: {'server_id': 's', 'description': '', 'schema': {'type': 'object'}} for name in (
            'search_passwords', 'get_password', 'browser_navigate', 'browser_snapshot', 'browser_type',
            'browser_click', 'browser_wait_for', 'browser_evaluate')}

    def call_tool(self, name, arguments, strict=False):
        self.calls.append((name, arguments))
        if name == 'search_passwords':
            return json.dumps([{'id': 'p1', 'label': 'deezer.com', 'username': EMAIL, 'url': 'https://www.deezer.com'}])
        if name == 'get_password':
            return json.dumps({'id': 'p1', 'username': EMAIL, 'password': PASSWORD})
        if name == 'browser_navigate':
            self.page = arguments['url']
            return f"### Page\n- Page URL: {self.page}"
        if name == 'browser_click' and 'Log in' in arguments.get('element', ''):
            self.signed_in = True
            self.page = 'https://www.deezer.com/en/'
        if name == 'browser_snapshot':
            if self.checks:
                self.checks -= 1
                return f"- Page URL: {self.page}\n- generic: Security check in progress"
            return f"- Page URL: {self.page}"
        if name == 'browser_evaluate':
            value = {'user_id': 7, 'arl': ARL} if self.signed_in else {'user_id': 0}
            return f"### Result\n{json.dumps(value)}\n### Ran Playwright code\n```js\n```"
        return f"### Page\n- Page URL: {self.page}"

    def chat(self, messages):
        self.chats += 1
        if not self.replies:
            return {'content': 'DONE'}
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, str):
            return {'content': reply}
        return {'content': '', 'tool_calls': [
            {'id': f'c{i}', 'function': {'name': name, 'arguments': json.dumps(args)}} for i, (name, args) in enumerate(reply)]}


@pytest.fixture
def saved(monkeypatch):
    kept = []
    monkeypatch.setattr(arl_auto, '_save', lambda arl: kept.append(arl) or True)
    monkeypatch.setattr(arl_auto, 'deezer_user_id', lambda arl: 7 if arl == ARL else 0)
    return kept


SIGN_IN = [
    [('search_passwords', {'query': 'deezer'})],
    [('get_password', {'id': 'p1'})],
    [('browser_navigate', {'url': arl_auto.LOGIN_URL})],
    [('browser_type', {'element': 'Email', 'target': 'e1', 'text': EMAIL}),
     ('browser_type', {'element': 'Password', 'target': 'e2', 'text': PASSWORD})],
    [('browser_click', {'element': 'Log in', 'target': 'e3'})],
    'DONE',
]


def test_a_browser_still_signed_in_gives_its_arl_without_asking_the_model(saved):
    gateway = FakeGateway(signed_in=True)
    assert arl_auto.renew(gateway) == (arl_auto.RENEWED, '')
    assert saved == [ARL] and gateway.chats == 0


def test_the_model_signs_in_and_the_code_saves_the_sessions_arl(saved, caplog):
    caplog.set_level(logging.DEBUG)
    gateway = FakeGateway(SIGN_IN)
    assert arl_auto.renew(gateway) == (arl_auto.RENEWED, '')
    assert saved == [ARL]
    assert PASSWORD not in caplog.text and EMAIL not in caplog.text and ARL not in caplog.text


def test_the_browser_only_opens_deezer_and_only_types_on_a_deezer_page(saved):
    gateway = FakeGateway([
        [('browser_type', {'element': 'Password', 'target': 'e2', 'text': PASSWORD})],
        [('browser_navigate', {'url': 'https://deezer.com.example.net/login'})],
        'STOPPED: nothing to sign in to'])
    assert arl_auto.renew(gateway)[0] == arl_auto.FAILED
    typed = [c for c in gateway.calls if c[0] in ('browser_type', 'browser_navigate') and c[1].get('url') != arl_auto.HOME_URL]
    assert typed == []                                   # both refused before reaching the browser


def test_a_captcha_or_wrong_password_stops_with_what_the_page_said(saved):
    gateway = FakeGateway(SIGN_IN[:5] + ['I typed it.\nSTOPPED: Your details are incorrect. Please try again.'])
    gateway.call_tool = (lambda original: lambda name, args, strict=False: (
        original(name, args, strict) if name != 'browser_click' else '- Page URL: ' + arl_auto.LOGIN_URL))(gateway.call_tool)
    assert arl_auto.renew(gateway) == (arl_auto.FAILED, 'Your details are incorrect. Please try again.')
    assert saved == []


def test_the_timed_security_check_is_waited_out_before_the_session_is_read(saved):
    gateway = FakeGateway(SIGN_IN, checks=2)
    assert arl_auto.renew(gateway)[0] == arl_auto.RENEWED
    waits = [c for c in gateway.calls if c[0] == 'browser_wait_for']
    assert len(waits) == 2


def test_an_unreachable_model_is_an_outage_not_a_failure(saved):
    gateway = FakeGateway([arl_auto.Unavailable('HTTP 503')])
    assert arl_auto.renew(gateway) == (arl_auto.UNAVAILABLE, 'HTTP 503')


def test_an_arl_deezer_does_not_accept_is_not_saved(saved, monkeypatch):
    monkeypatch.setattr(arl_auto, 'deezer_user_id', lambda arl: 0)
    assert arl_auto.renew(FakeGateway(signed_in=True))[0] == arl_auto.FAILED
    assert saved == []


def test_old_page_snapshots_are_shortened_but_the_latest_kept():
    messages = [{'role': 'tool', 'content': 'x' * 5000} for _ in range(4)]
    arl_auto._shorten_old_results(messages)
    assert [len(m['content']) < 5000 for m in messages] == [True, True, False, False]


@pytest.fixture
def bot(monkeypatch, tmp_path):
    flag = tmp_path / 'arl_stale.flag'
    flag.write_text('')
    alerts = []

    async def alert(message):
        alerts.append(message)
    monkeypatch.setattr(discord_bot, '_ARL_STALE_FLAG', str(flag))
    monkeypatch.setattr(discord_bot, 'send_arl_stale_alert', alert)
    monkeypatch.setattr(discord_bot, '_arl_alert_sent', False)
    monkeypatch.setattr(discord_bot, '_arl_alert_message', 'Deezer ARL is stale')
    monkeypatch.setattr(discord_bot, '_arl_auto_next', 0.0)
    monkeypatch.setattr(discord_bot, '_arl_auto_unreachable_since', None)
    clock = [1000.0]
    monkeypatch.setattr(discord_bot.time, 'monotonic', lambda: clock[0])

    def attempt(outcome):
        monkeypatch.setattr(arl_auto, 'renew', lambda: outcome)
        asyncio.run(discord_bot._renew_arl_automatically())
    return attempt, alerts, clock


def test_the_admin_hears_nothing_when_the_ai_renews_the_arl(bot):
    attempt, alerts, _clock = bot
    attempt((arl_auto.RENEWED, ''))
    assert alerts == []


def test_a_failed_sign_in_alerts_the_admin_once_with_the_reason(bot):
    attempt, alerts, clock = bot
    attempt((arl_auto.FAILED, 'Deezer asked for a code sent by email'))
    assert len(alerts) == 1 and 'a code sent by email' in alerts[0]
    clock[0] += discord_bot.ARL_AUTO_FAILED_RETRY_SECONDS
    attempt((arl_auto.FAILED, 'Deezer asked for a code sent by email'))
    assert len(alerts) == 1


def test_an_outage_alerts_only_after_it_lasts(bot):
    attempt, alerts, clock = bot
    attempt((arl_auto.UNAVAILABLE, 'HTTP 503'))
    assert alerts == [] and discord_bot._arl_auto_next == clock[0] + discord_bot.ARL_AUTO_RETRY_SECONDS
    clock[0] += discord_bot.ARL_AUTO_OUTAGE_ALERT_SECONDS
    attempt((arl_auto.UNAVAILABLE, 'HTTP 503'))
    assert len(alerts) == 1 and "couldn't be reached" in alerts[0]
