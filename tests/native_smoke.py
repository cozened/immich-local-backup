#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Host-side native template smoke test; uses only disposable Docker volumes."""
import argparse
import json
import re
import shlex
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
import xml.etree.ElementTree as ET


def smoke(image, auto_login=False):
    name = 'ilb-native-test-' + uuid.uuid4().hex[:12]
    username, password, key = 'synthetic-admin', 'abcd', 'synthetic-api-key-never-uploaded'
    template = Path(__file__).resolve().parents[1] / 'packaging/unraid-native.xml'
    flags = shlex.split(ET.parse(template).getroot().findtext('ExtraParams'))
    def docker(*args):
        return subprocess.run(['docker', *args], check=True, capture_output=True, text=True).stdout.strip()
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_): return None
    opener = urllib.request.build_opener(NoRedirect())
    started = False
    volumes = []
    try:
        for suffix in ('config', 'backups'):
            volume = name + '-' + suffix
            docker('volume', 'create', volume)
            volumes.append(volume)
        login_env = [] if auto_login else ['-e', 'ILB_ADMIN_USERNAME=' + username, '-e', 'ILB_ADMIN_PASSWORD=' + password]
        docker('run', '-d', '--pull=never', '--name', name, *flags,
               '--mount', f'type=volume,src={volumes[0]},dst=/config',
               '--mount', f'type=volume,src={volumes[1]},dst=/backups',
               '-e', 'PUID=99', '-e', 'PGID=100', *login_env,
               '-p', '127.0.0.1::8080', image)
        started = True
        binding = json.loads(docker('inspect', '--format', '{{json .NetworkSettings.Ports}}', name))['8080/tcp'][0]
        base = 'http://127.0.0.1:' + binding['HostPort']
        cookie = ''
        def request(path, values=None, authenticated=True):
            nonlocal cookie
            headers = {'Cookie': cookie} if authenticated else {}
            if values is not None:
                headers.update({'Content-Type': 'application/x-www-form-urlencoded', 'Origin': base})
            req = urllib.request.Request(base + path, data=urllib.parse.urlencode(values).encode() if values is not None else None, headers=headers)
            try: response = opener.open(req, timeout=3)
            except urllib.error.HTTPError as exc: response = exc
            with response:
                if authenticated and response.headers.get('Set-Cookie'):
                    cookie = response.headers['Set-Cookie'].split(';', 1)[0]
                return response.status, response.read().decode(), response.headers
        deadline = time.monotonic() + 15
        while True:
            try:
                if request('/healthz', authenticated=False)[0] == 200: break
            except (OSError, urllib.error.URLError): pass
            if time.monotonic() > deadline: raise AssertionError('Native startup did not become healthy')
            time.sleep(.1)
        if auto_login:
            username = 'admin'
            password = docker('exec', '--user', '99:100', name, 'python', '-c', "from ilb.setup import saved_credentials; print(saved_credentials('/config')[1])")
            assert password == 'immich-backup'
            logs = docker('logs', name)
            assert 'Default password: ' + password in logs
            shown = docker('exec', name, 'python', '-m', 'ilb.entrypoint', 'password')
            assert username in shown and password in shown
        code, _, headers = request('/', authenticated=False)
        assert code == 303 and headers['Location'] == '/login' and not headers.get('WWW-Authenticate')
        code, page, _ = request('/login')
        assert code == 200 and 'autocomplete="current-password"' in page and 'autocomplete="username"' in page
        csrf = re.search('name="csrf" value="([^"]+)"', page).group(1)
        assert request('/login', {'username': username, 'password': password, 'csrf': csrf})[0] == 303
        code, page, _ = request('/')
        assert code == 200 and 'Connect your photo library' in page
        code, about, _ = request('/about')
        assert code == 200 and 'immich-archiver by PixelUnion' in about
        assert '/pixelunioneu/immich-archiver/commit/' in about and 'Immich database' in about
        csrf = re.search('name="csrf" value="([^"]+)"', page).group(1)
        deadline = time.monotonic() + 5
        while True:
            code, setup_page, headers = request('/setup/save', {'csrf': csrf, 'name': 'synthetic', 'url': 'https://example.invalid', 'key': key})
            notice = re.search(r'<div role="status"[^>]*>([^<]*)</div>', setup_page)
            # Startup recovery briefly holds the same lock on real persistent storage.
            if code != 409 or not notice or notice.group(1) != 'Another backup is running': break
            if time.monotonic() > deadline: break
            time.sleep(.1)
        assert code == 303 and headers['Location'] == '/accounts?message=setup', (code, notice.group(1) if notice else 'Setup request failed')
        code, page, _ = request(headers['Location'])
        assert code == 200 and 'Setup complete' in page and key not in page and password not in page
        # Read as the application user, and inspect the actual app's UID/capabilities.
        verification = '''import json,pathlib,stat
c=pathlib.Path('/config'); s=json.loads((c/'settings.json').read_text()); a=s['accounts'][0]
assert not s['schedule_enabled'] and a['name']=='synthetic'
assert (c/a['key_file']).stat().st_mode & 0o777 == 0o600
login=c/'dashboard-auth.json' if (c/'dashboard-auth.json').exists() else c/'dashboard-token'
assert login.stat().st_mode & 0o777 == 0o600
assert c.stat().st_uid == 99 and pathlib.Path('/backups').stat().st_uid == 99
assert c.stat().st_mode & 0o777 == 0o700 and pathlib.Path('/backups').stat().st_mode & 0o777 == 0o755
assert pathlib.Path('/backups/.immich-local-backup').read_text().strip() == s['destination_id']
found=False
for p in pathlib.Path('/proc').glob('[0-9]*'):
 try:
  if b'ilb' not in (p/'cmdline').read_bytes().split(b'\\0'): continue
  status=(p/'status').read_text()
  assert 'Uid:\\t99\\t99\\t99\\t99' in status and 'Gid:\\t100\\t100\\t100\\t100' in status
  assert 'CapEff:\\t0000000000000000' in status
  found=True
 except (FileNotFoundError,ProcessLookupError): pass
assert found
print('Application UID/GID, zero effective capabilities, private keys and disabled schedule verified')'''
        print(docker('exec', '--user', '99:100', name, 'python', '-c', verification))
        logs = docker('logs', name)
        assert key not in logs
        if not auto_login: assert password not in logs
        else: assert logs.count('Default password: ' + password) == 1
        code, page, _ = request('/accounts')
        assert code == 200 and 'Remove account' in page
        csrf = re.search('name="csrf" value="([^"]+)"', page).group(1)
        assert request('/accounts/remove', {'csrf': csrf, 'name': 'synthetic', 'confirm': 'remove'})[0] == 303
        assert 'No accounts configured' in request('/accounts')[1]
        print(docker('exec', '--user', '99:100', name, 'python', '-c',
                     "import json,pathlib; c=pathlib.Path('/config'); s=json.loads((c/'settings.json').read_text()); assert s['accounts']==[] and not s['schedule_enabled']; assert not list((c/'keys').iterdir()); assert pathlib.Path('/backups/.immich-local-backup').is_file(); print('Last account removed; managed key deleted, destination retained')"))
        code, page, _ = request('/')
        csrf = re.search('name="csrf" value="([^"]+)"', page).group(1)
        assert request('/logout', {'csrf': csrf})[0] == 303
        assert request('/')[0] == 303
        code, page, _ = request('/login')
        csrf = re.search('name="csrf" value="([^"]+)"', page).group(1)
        code, _, headers = request('/login', {'username': username, 'password': password, 'csrf': csrf, 'remember': '1'})
        assert code == 303 and 'Max-Age=2592000' in headers['Set-Cookie']
        remembered_cookie = cookie
        print(docker('exec', '--user', '99:100', name, 'python', '-c',
                     "import json,pathlib; p=pathlib.Path('/config/dashboard-sessions.json'); assert p.stat().st_mode & 0o777 == 0o600; s=json.loads(p.read_text()); assert len(s['sessions'])==1; print('Remembered session saved privately')"))
        docker('stop', '--time', '8', name)
        code = int(docker('inspect', '--format', '{{.State.ExitCode}}', name))
        assert code == 130, f'Expected graceful SIGTERM handling, got exit {code}'
        docker('start', name)
        binding = json.loads(docker('inspect', '--format', '{{json .NetworkSettings.Ports}}', name))['8080/tcp'][0]
        base = 'http://127.0.0.1:' + binding['HostPort']
        deadline = time.monotonic() + 15
        while True:
            try:
                if request('/healthz', authenticated=False)[0] == 200: break
            except (OSError, urllib.error.URLError): pass
            if time.monotonic() > deadline: raise AssertionError('Empty-account service failed to restart')
            time.sleep(.1)
        assert cookie == remembered_cookie
        assert request('/login')[0] == 303
        assert 'No accounts configured' in request('/accounts')[1]
        docker('stop', '--time', '8', name)
        assert int(docker('inspect', '--format', '{{.State.ExitCode}}', name)) == 130
        print('Native template setup, authentication, last-account removal, remembered login across restart and init-forwarded shutdown passed; no remote API request made')
    finally:
        if started:
            docker('rm', '-f', name)
        for volume in volumes:
            docker('volume', 'rm', volume)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--auto-login', action='store_true', help='Test the shared first-start default password')
    parser.add_argument('--disposable', action='store_true', required=True, help='Acknowledge creation/removal of a synthetic container with no host data mounts')
    args = parser.parse_args()
    smoke(args.image, args.auto_login)
