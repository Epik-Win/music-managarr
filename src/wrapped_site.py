"""The website of the year in music (wrapped.py): open your link, sign in with Plex.

Every listener's link holds a key nobody can guess, and every address of the
site starts with one. To anything else, the site's own front page included, the
answer is an empty "not found". A link opens one listener's year, and only to
that listener: the Plex account that signs in must be theirs.

Signing in is Plex's own: the visitor is sent to plex.tv, comes back, and Plex
says whose account it is. MusicAI never sees a password, and keeps nothing of
the sign-in but the account's number: the access Plex grants is used for that
one question and thrown away.

Served on WRAPPED_PORT for a reverse proxy at WRAPPED_PUBLIC_URL.
"""
import collections
import json
import logging
import os
import secrets
import threading
import time
import uuid
from datetime import timedelta
from typing import Optional
from urllib.parse import urlencode

import requests
from flask import Flask, abort, g, redirect, render_template, request, send_file, session
from werkzeug.serving import WSGIRequestHandler, make_server

import wrapped

logger = logging.getLogger('musicai.wrapped')

PLEX = 'https://plex.tv/api/v2'
PRODUCT = 'MusicAI'
SIGN_INS_PER_MINUTE = 20
_sign_ins: collections.deque = collections.deque(maxlen=SIGN_INS_PER_MINUTE)

_HEADERS = {
    'Content-Security-Policy': (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        "media-src 'self'; form-action 'self' https://app.plex.tv; base-uri 'none'; frame-ancestors 'none'"),
    'Cache-Control': 'private, no-cache',
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
    'X-Robots-Tag': 'noindex, nofollow',
}


def _identity() -> dict:
    """The site's own secret, which signs its cookies, and the number Plex
    knows it by; made once."""
    path = wrapped.in_folder('site.json')
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except FileNotFoundError:
        pass
    os.makedirs(wrapped.folder(), exist_ok=True)
    identity = {'secret': secrets.token_hex(32), 'client': str(uuid.uuid4())}
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as fh:
        json.dump(identity, fh)
    return identity


# -- asking Plex who somebody is -----------------------------------------------------

def _plex_headers(client: str, token: str = '') -> dict:
    headers = {'Accept': 'application/json', 'X-Plex-Product': PRODUCT, 'X-Plex-Client-Identifier': client}
    return dict(headers, **{'X-Plex-Token': token}) if token else headers


def new_pin(client: str) -> dict:
    """What Plex needs to let somebody sign in here: its number and its code."""
    answer = requests.post(f'{PLEX}/pins', headers=_plex_headers(client), data={'strong': 'true'}, timeout=15)
    answer.raise_for_status()
    pin = answer.json()
    return {'id': int(pin['id']), 'code': str(pin['code'])}


def sign_in_address(client: str, code: str, back: str) -> str:
    """Plex's sign-in page, which returns to `back`."""
    return 'https://app.plex.tv/auth#?' + urlencode({
        'clientID': client, 'code': code, 'forwardUrl': back, 'context[device][product]': PRODUCT})


def account_behind(client: str, pin: dict) -> Optional[int]:
    """The plex.tv account that signed in with this pin; None when nobody has yet."""
    answer = requests.get(f"{PLEX}/pins/{pin['id']}", params={'code': pin['code']}, headers=_plex_headers(client), timeout=15)
    if answer.status_code == 404:              # expired
        return None
    answer.raise_for_status()
    token = answer.json().get('authToken')
    if not token:
        return None
    person = requests.get(f'{PLEX}/user', headers=_plex_headers(client, token), timeout=15)
    person.raise_for_status()
    return int(person.json()['id'])


# -- the site ------------------------------------------------------------------------

def create_app() -> Flask:
    identity = _identity()
    app = Flask('wrapped_site', template_folder=wrapped.WEB, static_folder=None)
    app.config.update(
        SECRET_KEY=identity['secret'], SESSION_COOKIE_NAME='wrapped', SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=wrapped.public_url().startswith('https://'),
        PERMANENT_SESSION_LIFETIME=timedelta(days=60), MAX_CONTENT_LENGTH=4096)

    def door(problem: str = '', waiting: bool = False, status: int = 200):
        return render_template('door.html', problem=problem, waiting=waiting, mark=wrapped.MARK), status

    @app.before_request
    def locked():
        """Whatever is asked for, nothing is answered without a listener's key."""
        g.record = wrapped.of_key((request.view_args or {}).get('key', ''))
        if g.record is None:
            abort(404)

    @app.after_request
    def protect(response):
        for name, value in _HEADERS.items():
            response.headers[name] = value
        return response

    @app.errorhandler(404)
    def nothing(_error):
        return '', 404

    def page(*parts) -> str:
        return '/' + '/'.join((g.record['key'], *parts))

    def is_theirs() -> bool:
        """Whether the Plex account signed in is the one this link is for."""
        return session.get('account') is not None and session['account'] == g.record.get('account')

    @app.get('/<key>')
    def without_slash(key):
        return redirect(page(''))

    @app.get('/<key>/')
    def home(key):
        if is_theirs() and g.record.get('page'):
            return send_file(wrapped.in_folder(g.record['page']), mimetype='text/html', max_age=0)
        if 'pin' in session:                   # back from Plex by hand, rather than sent here by it
            return redirect(page('signed-in'))
        return door()

    @app.post('/<key>/sign-in')
    def sign_in(key):
        now = time.monotonic()
        if len(_sign_ins) == _sign_ins.maxlen and now - _sign_ins[0] < 60:
            return door('Too many people are signing in. Try again in a minute.', status=429)
        _sign_ins.append(now)
        try:
            pin = new_pin(identity['client'])
        except (requests.RequestException, KeyError, ValueError) as exc:
            logger.warning(f"🎁 Plex gave no sign-in: {exc}")
            return door("Plex isn't answering. Try again in a moment.", status=502)
        session.clear()
        session['pin'] = pin
        return redirect(sign_in_address(identity['client'], pin['code'], f"{wrapped.link(g.record)}signed-in"))

    @app.get('/<key>/signed-in')
    def signed_in(key):
        if 'pin' not in session:
            return redirect(page(''))
        try:
            account = account_behind(identity['client'], session['pin'])
        except (requests.RequestException, KeyError, ValueError) as exc:
            logger.warning(f"🎁 Plex didn't say who signed in: {exc}")
            return door("Plex isn't answering. Try again in a moment.", status=502)
        if account is None:
            return door(waiting=True)
        session.clear()
        session['account'], session.permanent = account, True
        if not is_theirs():
            session.clear()
            return door("This link belongs to another Plex account. Sign in with the one it was sent to.", status=403)
        return redirect(page(''))

    @app.post('/<key>/sign-out')
    def sign_out(key):
        session.clear()
        return redirect(page(''))

    @app.get('/<key>/clip/<slot>')
    def clip(key, slot):
        name = (g.record.get('clips') or {}).get(slot) if is_theirs() else None
        path = wrapped.in_folder(name) if name else ''
        if not path or not os.path.exists(path):
            abort(404)
        return send_file(path, mimetype='audio/mpeg', conditional=True, max_age=3600)

    @app.get('/<key>/<any("site.css", "story.js"):name>')
    def asset(key, name):
        return send_file(os.path.join(wrapped.WEB, name), max_age=0)

    return app


class _Quiet(WSGIRequestHandler):
    def log_request(self, *args):
        pass


def serve(address: str = '0.0.0.0', on_port: Optional[int] = None):
    """Serve the site from a thread of this process."""
    server = make_server(address, wrapped.port() if on_port is None else on_port, create_app(), threaded=True,
                         request_handler=_Quiet)
    threading.Thread(target=server.serve_forever, name='wrapped-site', daemon=True).start()
    return server


def reachable(link: str) -> bool:
    """Whether a link really opens, so nobody is sent one that doesn't. Asked
    directly, then through METADATA_PROXY: a site may refuse a VPN's addresses."""
    proxy = os.environ.get('METADATA_PROXY', '').strip()
    for proxies in ({}, {'http': proxy, 'https': proxy}) if proxy else ({},):
        try:
            answer = requests.get(link, timeout=20, proxies=proxies)
            if answer.status_code == 200 and wrapped.MARK in answer.text[:2000]:
                return True
        except requests.RequestException as exc:
            logger.debug(f"The year in music isn't reached: {type(exc).__name__}")
    return False
