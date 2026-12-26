"""
Deezer's ARL renewed by the local AI
====================================
When Deezer's login expires, the local AI signs in to Deezer in a browser and
the new ARL is read from that browser's session, so downloads resume without
the admin. Everything goes through LiteLLM: the model, and two MCP servers on
its gateway, a browser and a password vault holding the Deezer login.

The model only drives the sign-in. The code reads the ARL from the session,
checks it with Deezer, and saves it exactly as the ARL page does
(arl_server.write_arl). The ARL page keeps working as the manual way.

Guards around the model:
  * the browser may only open deezer.com pages, and text is only typed into a
    deezer.com page;
  * tool arguments and results (which hold the password) are never logged;
  * a captcha, an emailed code or a wrong password stops the attempt: the
    admin is told what the page said.

Settings
--------
  ARL_AUTO_LOGIN=true       turn it on (off by default)
  ARL_AUTO_API_KEY          LiteLLM key allowed to use both MCP servers
  ARL_AUTO_API_BASE         LiteLLM's /v1 address (default LOCAL_AI_API_BASE)
  ARL_AUTO_MODEL            model that drives the browser (default LOCAL_AI_MODEL)
  ARL_AUTO_BROWSER_MCP      gateway name of the browser server (deezer_browser)
  ARL_AUTO_PASSWORDS_MCP    gateway name of the vault server (deezer_passwords)
  ARL_AUTO_MAX_STEPS        tool calls the model may make in one attempt (40)
"""

import json
import logging
import os
import re
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

logger = logging.getLogger('musicai.arl_auto')

LOGIN_URL = 'https://account.deezer.com/en/login/'
HOME_URL = 'https://www.deezer.com/en/'
DEEZER_DOMAIN = 'deezer.com'

# Outcomes of an attempt.
RENEWED = 'renewed'          # a new ARL is saved
UNAVAILABLE = 'unavailable'  # the AI or the gateway can't be reached: try again later
FAILED = 'failed'            # the sign-in didn't work: the admin is told why

# Reads the session in the browser: Deezer's own page API gives the signed-in
# user and, for that user, the ARL. It runs in the page, so its cookies go
# along; the result comes back to the code, never to the model.
SESSION_SCRIPT = """async () => {
  const gw = async (method, token) => (await fetch(
    `/ajax/gw-light.php?method=${method}&input=3&api_version=1.0&api_token=${token}`,
    {method: 'POST', credentials: 'include', body: '{}'})).json();
  const user = await gw('deezer.getUserData', '');
  const id = Number(user?.results?.USER?.USER_ID || 0);
  if (!id) return {user_id: 0};
  const arl = await gw('user.getArl', user.results.checkForm);
  return {user_id: id, arl: typeof arl?.results === 'string' ? arl.results : ''};
}"""

SYSTEM_PROMPT = """You sign in to Deezer in a web browser for a music server, so its downloads can resume.

Steps:
1. Call search_passwords with the query "deezer", then get_password with the id of the result, to get the Deezer email and password.
2. Call browser_navigate with https://account.deezer.com/en/login/ and then browser_snapshot.
3. If a cookie banner shows, click its "Refuse" button (or "Accept" when there is no Refuse).
4. Type the email into the "Email" box and the password into the "Password" box with browser_type, using the refs of the latest snapshot. Then click the "Log in" button.
5. Call browser_wait_for with time 3, then browser_snapshot. You are signed in once the page is no longer the login page.
6. A "Security check in progress" box with a timer is an automatic check, not a question for a person: call browser_wait_for with time 15 and then browser_snapshot until it is gone (it can take two minutes).

Rules:
- Use element refs only from the latest snapshot.
- Type the password only into Deezer's own "Password" box. Never open sites other than deezer.com.
- Never sign up, change settings, or use the Facebook, Google or Apple buttons.
- If the page shows a captcha, asks for a code sent by email or text message, says the email or password is wrong, or shows anything else only a person can handle, stop and answer: STOPPED: <what the page says>
- When you are signed in, answer: DONE"""

FINAL_STOPPED = re.compile(r'STOPPED\s*:\s*([^\n]+)', re.IGNORECASE)
# Deezer's proof-of-work check after "Log in": it passes by itself once its timer ends.
SECURITY_CHECK = 'Security check in progress'
SECURITY_CHECK_WAIT = 150
PAGE_URL = re.compile(r'Page URL:\s*(\S+)')
# Tools that put text into the page; only allowed on a deezer.com page.
TYPING_TOOLS = {'browser_type', 'browser_fill_form', 'browser_press_key', 'browser_select_option'}
# Long tool results (page snapshots) older than the last few are shortened, so
# a long sign-in stays within the model's context.
KEEP_FULL_RESULTS = 2
LONG_RESULT = 2000
RESULT_LIMIT = 16000


def enabled() -> bool:
    return os.environ.get('ARL_AUTO_LOGIN', '').strip().lower() in ('1', 'true', 'yes', 'on')


def _setting(name: str, fallback: str = '', default: str = '') -> str:
    value = (os.environ.get(name) or (os.environ.get(fallback) if fallback else '') or default).strip()
    return value


def _max_steps() -> int:
    try:
        return max(5, int(os.environ.get('ARL_AUTO_MAX_STEPS', '40')))
    except ValueError:
        return 40


def is_deezer_url(url: str) -> bool:
    host = (urlparse(url or '').hostname or '').lower()
    return host == DEEZER_DOMAIN or host.endswith('.' + DEEZER_DOMAIN)


class Unavailable(Exception):
    """The model or the MCP gateway can't be reached right now."""


class Gateway:
    """LiteLLM: chat completions, and the MCP tools of two servers through its
    REST routes (/mcp-rest/tools/list and /mcp-rest/tools/call)."""

    def __init__(self, base: str, key: str, model: str, servers: Tuple[str, ...], session=None):
        self.api = base.rstrip('/')
        self.root = re.sub(r'/v1$', '', self.api)
        self.model = model
        self.servers = servers
        self.http = session or requests.Session()
        self.http.headers.update({'Authorization': f'Bearer {key}'})
        self.tools: Dict[str, Dict] = {}

    def _post(self, url: str, body: dict, timeout: float) -> dict:
        try:
            resp = self.http.post(url, json=body, timeout=timeout)
        except requests.RequestException as exc:
            raise Unavailable(f'{type(exc).__name__}') from exc
        if resp.status_code >= 500 or resp.status_code in (401, 403, 404, 429):
            raise Unavailable(f'HTTP {resp.status_code}')
        try:
            return resp.json()
        except ValueError as exc:
            raise Unavailable('a reply that is not JSON') from exc

    def load_tools(self) -> None:
        try:
            resp = self.http.get(f'{self.root}/mcp-rest/tools/list', timeout=60)
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise Unavailable(f'tool list: {type(exc).__name__}') from exc
        tools = {}
        for tool in data.get('tools') or []:
            info = tool.get('mcp_info') or {}
            if info.get('server_name') in self.servers:
                tools[tool['name']] = {
                    'server_id': info.get('server_id'),
                    'description': tool.get('description') or '',
                    'schema': tool.get('inputSchema') or tool.get('input_schema') or {'type': 'object'},
                }
        missing = [name for name in ('browser_navigate', 'browser_evaluate', 'get_password') if name not in tools]
        if missing:
            raise Unavailable(f"the gateway doesn't offer {', '.join(missing)} on this key")
        self.tools = tools

    def call_tool(self, name: str, arguments: dict, strict: bool = False) -> str:
        """The tool's text. A failed call comes back as an error text for the
        model to read, or with strict raises Unavailable (the code's own calls:
        a browser that can't be reached is an outage, not a failed sign-in)."""
        tool = self.tools[name]
        try:
            resp = self.http.post(f'{self.root}/mcp-rest/tools/call', timeout=120, json={
                'server_id': tool['server_id'], 'name': name, 'arguments': arguments})
        except requests.RequestException as exc:
            raise Unavailable(f'{name}: {type(exc).__name__}') from exc
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code >= 400 or not isinstance(data, dict) or data.get('detail'):
            if strict:
                raise Unavailable(f'{name}: HTTP {resp.status_code}')
            detail = data.get('detail') if isinstance(data, dict) else None
            return f"Error: {json.dumps(detail)[:500] if detail else f'HTTP {resp.status_code}'}"
        texts = [part.get('text', '') for part in (data.get('content') or []) if isinstance(part, dict)]
        return '\n'.join(texts)

    def chat(self, messages: List[dict]) -> dict:
        functions = [{'type': 'function', 'function': {
            'name': name, 'description': tool['description'][:1000], 'parameters': tool['schema']}}
            for name, tool in self.tools.items()]
        data = self._post(f'{self.api}/chat/completions', {
            'model': self.model, 'messages': messages, 'tools': functions, 'tool_choice': 'auto',
            'temperature': 0, 'max_tokens': 1024}, timeout=300)
        try:
            return data['choices'][0]['message']
        except (KeyError, IndexError, TypeError) as exc:
            raise Unavailable('a reply without a message') from exc


def _evaluate_result(text: str) -> Optional[dict]:
    """The value a browser_evaluate returned (Playwright MCP prints it under
    "### Result")."""
    match = re.search(r'### Result\s*\n(.*?)(?:\n### |\Z)', text, re.DOTALL)
    if not match:
        return None
    try:
        value = json.loads(match.group(1).strip())
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def read_session(gateway: Gateway) -> Tuple[int, str]:
    """(Deezer user id, ARL) of the browser's session; (0, '') when signed out."""
    gateway.call_tool('browser_navigate', {'url': HOME_URL}, strict=True)
    value = _evaluate_result(gateway.call_tool('browser_evaluate', {'function': SESSION_SCRIPT}, strict=True)) or {}
    try:
        user_id = int(value.get('user_id') or 0)
    except (TypeError, ValueError):
        user_id = 0
    arl = value.get('arl') if isinstance(value.get('arl'), str) else ''
    return user_id, (arl or '').strip()


def deezer_user_id(arl: str) -> int:
    """The Deezer user an ARL signs in as; 0 when Deezer doesn't accept it."""
    try:
        resp = requests.get(
            'https://www.deezer.com/ajax/gw-light.php',
            params={'method': 'deezer.getUserData', 'api_version': '1.0', 'api_token': '', 'input': '3'},
            cookies={'arl': arl}, timeout=15,
            headers={'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
                                   'Chrome/142.0.0.0 Safari/537.36'})
        return int(((resp.json().get('results') or {}).get('USER') or {}).get('USER_ID') or 0)
    except Exception:
        return 0


def _guard(name: str, arguments: dict, page_url: str) -> Optional[str]:
    """Why a tool call is refused, or None to run it."""
    if name == 'browser_navigate' and not is_deezer_url(str(arguments.get('url') or '')):
        return 'Refused: only deezer.com pages may be opened.'
    if name in TYPING_TOOLS and not is_deezer_url(page_url):
        return 'Refused: text may only be entered on a deezer.com page. Open the Deezer login page first.'
    return None


def _shorten_old_results(messages: List[dict]) -> None:
    tool_indexes = [i for i, m in enumerate(messages) if m.get('role') == 'tool']
    for i in tool_indexes[:-KEEP_FULL_RESULTS]:
        content = messages[i].get('content') or ''
        if len(content) > LONG_RESULT:
            messages[i]['content'] = content[:300] + '\n(older page state left out)'


def sign_in(gateway: Gateway) -> Tuple[bool, str]:
    """Let the model sign in. Returns (finished, what it said when it stopped)."""
    messages: List[dict] = [
        {'role': 'system', 'content': SYSTEM_PROMPT},
        {'role': 'user', 'content': "Deezer's login has expired. Sign in to Deezer now."},
    ]
    page_url = ''
    deadline = time.monotonic() + 15 * 60
    steps = 0
    while steps < _max_steps() and time.monotonic() < deadline:
        _shorten_old_results(messages)
        message = gateway.chat(messages)
        calls = message.get('tool_calls') or []
        messages.append({'role': 'assistant', 'content': message.get('content') or '',
                         **({'tool_calls': calls} if calls else {})})
        if not calls:
            answer = (message.get('content') or '').strip()
            stopped = FINAL_STOPPED.findall(answer)
            if stopped:
                return False, stopped[-1].strip()[:300]
            return True, answer[:300]
        for call in calls:
            steps += 1
            function = call.get('function') or {}
            name = function.get('name') or ''
            try:
                arguments = json.loads(function.get('arguments') or '{}')
            except ValueError:
                arguments = {}
            if name not in gateway.tools:
                result = f'Unknown tool: {name}'
            else:
                result = _guard(name, arguments, page_url)
                if result is None:
                    result = gateway.call_tool(name, arguments)
                    seen = PAGE_URL.findall(result)
                    if seen:
                        page_url = seen[-1]
            host = urlparse(page_url).hostname or '-'
            logger.info(f"🔑 Deezer sign-in step {steps}: {name} ({host})")
            messages.append({'role': 'tool', 'tool_call_id': call.get('id') or name,
                             'content': result[:RESULT_LIMIT]})
    return False, 'the sign-in took too many steps'


def wait_out_security_check(gateway: Gateway) -> None:
    """Let Deezer's timed security check finish before the session is read
    (reading it opens another page, which would cut the check short)."""
    waited = 0
    while waited < SECURITY_CHECK_WAIT:
        if SECURITY_CHECK not in gateway.call_tool('browser_snapshot', {}):
            return
        gateway.call_tool('browser_wait_for', {'time': 15})
        waited += 15


def _save(arl: str) -> bool:
    import arl_server
    return arl_server.write_arl(arl)


def renew(gateway: Optional[Gateway] = None) -> Tuple[str, str]:
    """Sign in and save a new ARL. Returns (RENEWED | UNAVAILABLE | FAILED, detail)."""
    if gateway is None:
        key = _setting('ARL_AUTO_API_KEY')
        base = _setting('ARL_AUTO_API_BASE', 'LOCAL_AI_API_BASE')
        if not key or not base:
            return FAILED, 'ARL_AUTO_API_KEY or the LiteLLM address is not set'
        gateway = Gateway(base, key, _setting('ARL_AUTO_MODEL', 'LOCAL_AI_MODEL', 'general'),
                          (_setting('ARL_AUTO_BROWSER_MCP', default='deezer_browser'),
                           _setting('ARL_AUTO_PASSWORDS_MCP', default='deezer_passwords')))
    try:
        gateway.load_tools()
        user_id, arl = read_session(gateway)
        said = ''
        if not user_id:
            logger.info("🔑 Deezer's login expired: the local AI is signing in to Deezer")
            finished, said = sign_in(gateway)
            wait_out_security_check(gateway)
            user_id, arl = read_session(gateway)
            if not user_id:
                if not finished:
                    return FAILED, said or 'the sign-in stopped'
                return FAILED, "the sign-in ended but the browser isn't signed in to Deezer"
    except Unavailable as exc:
        logger.info(f"🔑 Automatic Deezer sign-in can't run now: {exc}")
        return UNAVAILABLE, str(exc)
    if not arl:
        return FAILED, "the browser is signed in but Deezer gave no ARL"
    if deezer_user_id(arl) != user_id:
        return FAILED, "Deezer doesn't accept the ARL read from the browser"
    if not _save(arl):
        return FAILED, 'the new ARL could not be saved'
    logger.info(f"🔑 Deezer's login renewed by the local AI (ARL of {len(arl)} characters saved)")
    return RENEWED, ''
