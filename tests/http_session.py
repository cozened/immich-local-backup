# SPDX-License-Identifier: AGPL-3.0-only
"""Real form-login helper shared by the dashboard HTTP checks."""
import re
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def request(base, path, data=None, headers=None):
    headers = dict(headers or {})
    if data is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    req = urllib.request.Request(base + path, data=urllib.parse.urlencode(data).encode() if data is not None else None, headers=headers)
    try:
        response = urllib.request.build_opener(NoRedirect()).open(req, timeout=5)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.status, response.read().decode(), response.headers


def sign_in(base, username, password, remember=False):
    _, page, headers = request(base, '/login')
    cookie = headers['Set-Cookie'].split(';', 1)[0]
    csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    values = {'username': username, 'password': password, 'csrf': csrf}
    if remember:
        values['remember'] = '1'
    status, page, headers = request(base, '/login', values, {'Cookie': cookie, 'Origin': base})
    return status, page, headers, headers.get('Set-Cookie', cookie).split(';', 1)[0]


def login_cookie(base, username, password):
    status, _, headers, cookie = sign_in(base, username, password)
    assert status == 303 and headers['Location'] == '/', f'Login failed: HTTP {status}'
    return cookie
