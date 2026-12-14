# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import datetime as dt
import hmac
import html
import json
import threading
import time
import urllib.parse
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

from . import accounts, reporting, email_settings
from .auth import Sessions
from .setup import initialize as initialize_web, dashboard_cookie_namespace
from .control import job_state, request as request_control
from .notify import send
from .runner import database, load_config, lock, run
from .schedule import WEEKDAYS, description, next_run, validate_schedule
from .storage import BackupError, atomic_json, private_text, safe_path


def esc(value):
    return html.escape(str(value), quote=True)


def byte_size(value):
    value = float(value or 0)
    for unit in ('B', 'kB', 'MB', 'GB', 'TB'):
        if value < 1000 or unit == 'TB':
            return f'{value:,.1f} {unit}'
        value /= 1000


def time_text(value, zone='UTC'):
    if not value:
        return 'Not finished'
    try:
        return dt.datetime.fromisoformat(value).astimezone(ZoneInfo(zone)).strftime('%d %b %Y · %H:%M:%S %Z')
    except (ValueError, TypeError):
        return str(value)


def next_start_text(config, now, last_started, busy=False):
    if not config.get('schedule_enabled', True):
        return 'Automatic backups are disabled.'
    if not any(account.get('enabled', True) for account in config['accounts']):
        return 'No accounts enabled for automatic backups.'
    upcoming = next_run(config, now, last_started)
    if upcoming <= now.astimezone(dt.timezone.utc):
        return 'Backup is due; waiting for the current run to finish.' if busy else 'Backup is due now; the scheduler checks every 30 seconds.'
    local = upcoming.astimezone(ZoneInfo(config.get('timezone', 'UTC')))
    return 'Next automatic backup: ' + local.strftime('%A %d %b %Y · %H:%M %Z')


CSS = '''
:root{color-scheme:dark;font-family:system-ui,sans-serif;background:#101619;color:#edf3f1}
*{box-sizing:border-box}body{margin:0}a{color:#a8e9d2;text-decoration:none}a:hover{text-decoration:underline}
.shell{display:grid;grid-template-columns:220px 1fr;min-height:100vh}aside{background:#151e21;padding:30px 24px;border-right:1px solid #2b393e}
.brand{font-weight:750;font-size:20px;line-height:1.3;margin-bottom:36px}.brand span{display:block;color:#a8e9d2}
nav a{display:block;padding:12px;margin:4px 0;border-radius:8px;color:#c2d0ce}nav a.active{background:#294139;color:#c2f5df}
main{padding:38px 5vw;max-width:1400px;width:100%}h1{font-size:30px;margin:0 0 8px}h2{font-size:20px;margin:0 0 18px}h3{margin:0 0 8px;font-size:17px}
p{line-height:1.6}.muted,small{color:#a7bab7}.muted{margin:0 0 26px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:16px;margin-bottom:22px}.grid .card{margin-bottom:0}
.card{background:#182226;border:1px solid #314147;border-radius:12px;padding:22px;margin:0 0 20px}.metric{font-size:26px;font-weight:700;margin:8px 0}
.row{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}.buttons{display:flex;gap:10px;flex-wrap:wrap}.buttons form{margin:0}
button,.button{font:inherit;border:1px solid #425a60;border-radius:8px;background:#293e44;color:#edf3f1;padding:10px 16px;cursor:pointer;display:inline-block}
button.primary{background:#b5edcf;color:#10261b;border-color:#b5edcf;font-weight:650}button.danger{background:#492f33;border-color:#87545c}button:disabled{opacity:.45;cursor:default}
label{display:block;color:#d7e5e1;margin:15px 0 6px}input,select{font:inherit;background:#10191c;color:#edf3f1;border:1px solid #456068;border-radius:7px;padding:10px 12px;width:100%;max-width:650px}
input[type=checkbox]{width:auto;margin-right:8px}.check{display:flex;align-items:center;gap:5px}.form-footer{margin-top:18px}.badge{display:inline-block;padding:4px 9px;border-radius:20px;background:#2b3b40;color:#c9dad7;font-size:13px}
fieldset{border:1px solid #456068;border-radius:8px;margin:20px 0;padding:14px;max-width:650px}legend{padding:0 8px;color:#d7e5e1}.weekdays{display:flex;flex-wrap:wrap;gap:8px 20px}.weekdays label{margin:4px 0}
form:has(#frequency option[value="daily"]:checked) #weekly-days{display:none}
form:not(:has(#notification-mode option[value="weekly"]:checked)) #summary-weekday{display:none}
form:has(#notification-mode option[value="issues_only"]:checked) #summary-time,form:has(#notification-mode option[value="every_success"]:checked) #summary-time{display:none}
.badge.verified{background:#25473a;color:#b5edcf}.badge.failed,.badge.interrupted{background:#502e34;color:#ffccd2}.badge.running,.badge.paused{background:#41402a;color:#f5e6a5}
.notice{padding:15px 18px;border:1px solid #45675c;border-radius:9px;background:#20382e;margin:0 0 24px}.error{border-color:#87545c;background:#402b30}
.history{margin-top:12px;padding-top:16px;border-top:1px solid #314147}.history p{margin:6px 0}.pair{display:grid;grid-template-columns:1fr 1fr;gap:20px}.wrap{overflow-wrap:anywhere}
footer{color:#91a8a3;font-size:13px;margin-top:28px}details summary{cursor:pointer;color:#b5d7cc}dl{margin:8px 0}dt{color:#a7bab7;font-size:13px}dd{margin:4px 0 14px}
.login-shell{min-height:100vh;display:grid;place-items:center;padding:24px}.login-card{width:100%;max-width:440px;padding:32px}.login-card .brand{margin-bottom:28px}.login-card h1{font-size:26px}.login-card input{max-width:none}.login-card button{width:100%;margin-top:24px}.login-card .muted{margin-bottom:20px}.logout{margin-top:24px}.logout button{padding:8px 12px}
@media(max-width:760px){.shell{display:block}aside{padding:18px 20px;border-right:0;border-bottom:1px solid #2b393e}.brand{margin:0 0 12px;font-size:18px}.brand span{display:inline}nav{display:flex;gap:8px}nav a{padding:8px}main{padding:25px 18px}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.metric{font-size:22px}.pair{grid-template-columns:1fr}}
'''


def make_server(config_dir, token, address, engine='/usr/local/bin/immich-archiver', source_dir='/usr/share/immich-local-backup', backup_root='/backups', username='admin', secure_cookies=False):
    config_dir = Path(config_dir)
    sessions = Sessions(username, token, secure=secure_cookies, namespace=dashboard_cookie_namespace(config_dir))
    worker_lock = threading.Lock()
    workers = []
    closing = threading.Event()

    def start_backup():
        with worker_lock:
            if closing.is_set():
                raise BackupError("The service is stopping; try again after it restarts")
            handle = lock(config_dir)
            try:
                config = load_config(config_dir)
                if not any(a.get('enabled', True) for a in config['accounts']):
                    raise BackupError('Enable at least one account before starting a backup')
                def execute():
                    try:
                        if not closing.is_set():
                            run(config_dir, engine, acquired_lock=handle)
                    except BaseException:
                        # run records interruption/failure; never print arbitrary request data.
                        print('Background backup ended; check backup history.', flush=True)
                    finally:
                        handle.close()
                thread = threading.Thread(target=execute, daemon=True, name='web-backup')
                workers[:] = [w for w in workers if w.is_alive()]
                workers.append(thread)
                thread.start()
            except BaseException:
                handle.close()
                raise

    def stop_backup():
        closing.set()
        with worker_lock:
            active = [w for w in workers if w.is_alive()]
        if active:
            deadline = time.monotonic() + 2
            state = job_state(config_dir)
            while any(w.is_alive() for w in active) and (not state or state['state'] not in ('running', 'paused')) and time.monotonic() < deadline:
                time.sleep(0.03)
                state = job_state(config_dir)
            if state and state['state'] in ('running', 'paused'):
                request_control(config_dir, state['run'], 'stop')
            for thread in active:
                thread.join(timeout=75)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def authorized(self):
            self.session_id = sessions.read_cookie(self.headers.get('Cookie'))
            self.session = sessions.lookup(self.session_id)
            if self.session and self.session['authenticated']:
                self.csrf = self.session['csrf']
                return True
            self.respond(303, 'text/plain', b'', {'Location': '/login'})
            return False

        def render_login(self, message='', status=200):
            previous = sessions.read_cookie(self.headers.get('Cookie'))
            entry = sessions.lookup(previous)
            if entry and entry['authenticated']:
                self.respond(303, 'text/plain', b'', {'Location': '/'})
                return
            value, entry = (previous, entry) if entry else sessions.issue(previous=previous)
            notice = f'<div role="alert" class="notice error">{esc(message)}</div>' if message else ''
            body = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Sign in · Immich Local Backup</title><style>{CSS}</style></head>'
                    '<body><main class="login-shell"><section class="card login-card"><div class="brand">Immich <span>Local Backup</span></div><h1>Sign in</h1>'
                    '<p class="muted">Manage your local photo backup.</p>'
                    f'{notice}<form method="post" action="/login" autocomplete="on"><input type="hidden" name="csrf" value="{entry["csrf"]}">'
                    '<label for="username">Username</label><input id="username" name="username" type="text" autocomplete="username" autocapitalize="none" spellcheck="false" required maxlength="64" autofocus>'
                    '<label for="password">Password</label><input id="password" name="password" type="password" autocomplete="current-password" required maxlength="4096">'
                    '<button class="primary" type="submit">Sign in</button></form></section></main></body></html>').encode()
            self.respond(status, 'text/html; charset=utf-8', body, {'Set-Cookie': sessions.cookie(value)})

        def login(self, data):
            previous = sessions.read_cookie(self.headers.get('Cookie'))
            entry = sessions.lookup(previous)
            if not entry or not hmac.compare_digest(data.get('csrf', '').encode(), entry['csrf'].encode()):
                self.respond(403, 'text/plain', b'Sign-in form expired; reload the sign-in page and try again.\n')
                return
            result = sessions.credentials(self.client_address[0], data.get('username', ''), data.get('password', ''))
            if result != 'valid':
                message = 'Too many attempts. Wait a minute and try again.' if result == 'limited' else 'Username or password is incorrect.'
                self.render_login(message, 429 if result == 'limited' else 401)
                return
            value, _ = sessions.issue(authenticated=True, previous=previous)
            self.respond(303, 'text/plain', b'', {'Location': '/', 'Set-Cookie': sessions.cookie(value)})

        def do_GET(self):
            if self.path == '/healthz':
                self.respond(200, 'text/plain', b'alive\n')
                return
            route = urllib.parse.urlsplit(self.path).path
            if route == '/login':
                self.render_login()
                return
            if route not in ('/', '/accounts', '/settings', '/setup', '/about', '/source.tar.gz', '/license'):
                self.respond(404, 'text/plain', b'Page not found.\n')
                return
            if not self.authorized():
                return
            if route in ('/source.tar.gz', '/license'):
                filename = 'source.tar.gz' if route == '/source.tar.gz' else 'LICENSE'
                try:
                    payload = (Path(source_dir) / filename).read_bytes()
                except OSError:
                    self.respond(503, 'text/plain', b'Matching source/license unavailable in this image. Use the source supplied with your distribution.\n')
                    return
                headers = {'Content-Disposition': 'attachment; filename="immich-local-backup-source.tar.gz"'} if route == '/source.tar.gz' else None
                self.respond(200, 'application/gzip' if route == '/source.tar.gz' else 'text/plain; charset=utf-8', payload, headers)
                return
            if route == '/about':
                self.render_about()
                return
            if not (config_dir / 'settings.json').exists():
                self.render_setup()
                return
            if route == '/setup':
                self.respond(303, 'text/plain', b'', {'Location': '/accounts'})
                return
            messages = {'email_disabled': 'Email delivery disabled. Queued messages are retained.', 'email_saved': 'Email settings saved for testing. Current delivery remains active.', 'email_test': 'Test email accepted by the provider. Check your inbox, then confirm and activate.', 'email_activated': 'Container email activated. Queued Unraid notifications will migrate automatically; the legacy helper can be removed after the queue drains.', 'saved': 'Settings saved.', 'added': 'Account added. Its key is stored privately.', 'setup': 'Setup complete. Test the connection, then start a supervised backup. Daily scheduling is off until you enable it.',
                        'key': 'API key replaced and account identity checked.', 'enabled': 'Account backup setting updated.',
                        'removed': 'Account removed from future backups. Existing archives and backup history were kept.',
                        'started': 'Backup started. Refresh to follow progress.', 'pause': 'Pause requested. Current I/O may take a moment to finish.',
                        'resume': 'Resume requested.', 'stop': 'Stop requested. Downloaded originals will be retained.',
                        'test': 'Test notification requested. Confirm receipt through your configured channels.',
                        'connection': 'Account identity and photo listing succeeded. Original-download access will be checked during backup.'}
            code = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('message', [''])[0]
            try:
                self.render(route, messages.get(code, ''))
            except Exception:
                self.respond(503, 'text/plain', b'Status unavailable; check local configuration.\n')

        def form(self, action, content, label, style='', disabled=False):
            return (f'<form method="post" action="{action}"><input type="hidden" name="csrf" value="{self.csrf}">{content}'
                    f'<button class="{style}" type="submit" {"disabled" if disabled else ""}>{label}</button></form>')

        def navigation(self, route):
            return ''.join(f'<a href="{path}" class="{"active" if path == route else ""}">{name}</a>' for path, name in (('/', 'Overview'), ('/accounts', 'Accounts'), ('/settings', 'Settings'), ('/about', 'About')))

        def render_about(self):
            content = ('<section class="card"><h2>How your backup works</h2>'
                       '<p>Immich Local Backup saves original photos and videos from your Immich accounts to storage you control. It runs as a Docker container; Unraid uses the same app with an optional template and notification helper.</p>'
                       '<ol><li>Add each account with its own read/download API key. Each account gets a separate archive folder.</li>'
                       '<li>Start a backup yourself or enable a daily or weekly schedule. The app checks existing originals and downloads new media.</li>'
                       '<li>After downloading, the app checks the server inventory again and verifies file checksums. A run is marked <strong>Verified</strong> only when every enabled account passes.</li></ol>'
                       '<p>Originals already archived are retained when removed from Immich. This app does not edit or delete remote photos.</p></section>'
                       '<section class="card"><h2>Powered by PixelUnion’s immich-archiver</h2>'
                       '<p>Downloads use <a href="https://github.com/pixelunioneu/immich-archiver" rel="noreferrer">immich-archiver by PixelUnion</a>. '
                       'This image bundles upstream revision <a href="https://github.com/pixelunioneu/immich-archiver/commit/05d0522d0bf35a2440d624a9735df8edfb4e8a5f" rel="noreferrer"><code>05d0522</code></a> '
                       'with local changes for safe file paths, download checksum checks and write-error handling.</p>'
                       '<p>Immich Local Backup adds account management, scheduling, backup controls, archive verification, history and notifications around that download engine. The bundled engine is pinned; it is not automatically replaced with the latest upstream version.</p>'
                       '<p class="muted">This is an independent project. No endorsement by Immich or PixelUnion is implied.</p></section>'
                       '<section class="card"><h2>Your files and recovery</h2>'
                       '<p>Your originals are ordinary files in <code>/backups/&lt;account&gt;/&lt;year&gt;/&lt;year&gt;-&lt;month&gt;/</code>. '
                       'Open or copy them directly, even without this app or access to your Immich provider. To rebuild a photo library, upload the originals into a new account.</p>'
                       '<p>This version focuses on original photos and videos. It does not back up the Immich database or provide a complete restore of albums, faces, sharing or account settings. Metadata sidecars do not recreate all of that state.</p>'
                       '<p>Verification checks file integrity; also try opening or restoring sample photos and videos. Keep another copy on separate storage.</p></section>'
                       '<section class="card"><h2>Notifications and source code</h2>'
                       '<p>Results can go directly through Resend or SMTP configured in Settings. Older installations may still use the legacy Unraid notification bridge. Queued or dispatched notifications do not prove an email arrived. Test receipt; independent monitoring for a missed backup is not built in yet.</p>'
                       '<p>The app is licensed under <a href="/license">GNU AGPL-3.0-only</a>. '
                       '<a href="/source.tar.gz">Download the source supplied with this image</a>, including the modified archiver and build inputs. '
                       'Your API keys, settings and backed-up photos are excluded.</p></section>')
            body = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>About · Immich Local Backup</title><style>{CSS}</style></head>'
                    f'<body><div class="shell"><aside><div class="brand">Immich <span>Local Backup</span></div><nav>{self.navigation("/about")}</nav>{self.form("/logout", "", "Sign out", "logout")}</aside>'
                    '<main><h1>About Immich Local Backup</h1><p class="muted">How your originals reach local storage, and what this backup protects.</p>'
                    f'{content}</main></div></body></html>').encode()
            self.respond(200, 'text/html; charset=utf-8', body)

        def render_setup(self, message='', error=False, status=200):
            notice = f'<div role="status" class="notice {"error" if error else ""}">{esc(message)}</div>' if message else ''
            fields = ('<label for="setup-name">Account label</label><input id="setup-name" name="name" required maxlength="40" placeholder="John Doe">'
                      '<p><small>ASCII letters, numbers, spaces, underscores and hyphens; start with a letter and do not end with a space. This becomes the archive folder name.</small></p>'
                      '<label for="setup-url">Immich server</label><input id="setup-url" name="url" type="url" required placeholder="https://x.pixelunion.eu" maxlength="2048">'
                      '<label for="setup-key">API key</label><input id="setup-key" name="key" type="password" required maxlength="4096" autocomplete="new-password">'
                      '<p><small>Use user.read, asset.read and asset.download permissions. Your key is stored privately and is never displayed after saving.</small></p>')
            form = self.form('/setup/save', fields, 'Save first account', 'primary')
            body = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Set up · Immich Local Backup</title><style>{CSS}</style></head>'
                    '<body><div class="shell"><aside><div class="brand">Immich <span>Local Backup</span></div><nav>First-time setup<a href="/about">About</a></nav>' + self.form('/logout', '', 'Sign out', 'logout') + '</aside><main><h1>Connect your photo library</h1>'
                    '<p class="muted">Save your first account, test its connection, then start your first local backup.</p>'
                    f'{notice}<section class="card"><h2>First account</h2>{form}</section>'
                    '<p class="muted">The backup folder selected in Docker or Unraid must be empty and dedicated to this app. Existing archives require their original configuration. Setup does not download photos; daily scheduling starts disabled.</p>'
                    '<footer>AGPL-3.0-only · <a href="/source.tar.gz">Source code</a> · <a href="/license">License</a></footer></main></div></body></html>').encode()
            self.respond(status, 'text/html; charset=utf-8', body)

        def render(self, route, message='', error=False, status=200):
            config = load_config(config_dir)
            zone = config.get("timezone", "UTC")
            with contextlib.closing(database(config_dir)) as db:
                rows = db.execute('SELECT id,started,finished,status,summary,notification FROM runs ORDER BY started DESC LIMIT 100').fetchall()
            state = job_state(config_dir)
            busy = False
            try:
                with lock(config_dir):
                    pass
            except BackupError:
                busy = True
            active = busy and state and state['state'] in ('running', 'paused')
            schedule_status = next_start_text(config, dt.datetime.now(dt.timezone.utc), rows[0][1] if rows else None, busy)
            progress_path = safe_path(config_dir, 'progress.json')
            progress = json.loads(progress_path.read_text()) if progress_path.exists() else {}
            account_states = {}
            last_verified = {}
            for _, started, _, outcome, summary, _ in rows:
                for result in json.loads(summary):
                    name = result['account']
                    account_states.setdefault(name, (started, result))
                    if result['status'] == 'verified':
                        last_verified.setdefault(name, (started, result))
            # Disabled accounts may have last succeeded before the recent history window.
            with contextlib.closing(database(config_dir)) as db:
                for account in config['accounts']:
                    if account['name'] not in last_verified:
                        old = db.execute("SELECT r.started,e.value FROM runs r,json_each(r.summary) e WHERE json_extract(e.value,'$.account')=? AND json_extract(e.value,'$.status')='verified' ORDER BY r.started DESC LIMIT 1", (account['name'],)).fetchone()
                        if old:
                            last_verified[account['name']] = (old[0], json.loads(old[1]))
            tabs = self.navigation(route)
            notice = f'<div role="status" class="notice {"error" if error else ""}">{esc(message)}</div>' if message else ''
            if route == '/':
                title, subtitle = 'Your local photo backup', 'Original photos and videos, backed up from your Immich accounts.'
                enabled = sum(a.get('enabled', True) for a in config['accounts'])
                total_bytes = sum(v[1].get('bytes', 0) for v in last_verified.values())
                total_files = sum(v[1].get('files', 0) for v in last_verified.values())
                status_label = state['state'] if active else (rows[0][3] if rows else 'Ready')
                content = '<div class="grid">' + ''.join(f'<section class="card"><small>{label}</small><div class="metric">{esc(value)}</div></section>' for label, value in (('Backup status', status_label.title()), ('Accounts enabled', f'{enabled} / {len(config["accounts"])}'), ('Last verified originals', f'{total_files:,}'), ('Last verified size', byte_size(total_bytes)))) + '</div>'
                content += '<p class="muted">Accounts: ' + esc(', '.join(a['name'] for a in config['accounts'])) + '</p>'
                content += '<p class="muted">' + esc(description(config)) + '<br>' + esc(schedule_status) + '</p>'
                controls = self.form('/jobs/start', '', 'Start backup', 'primary', busy or not enabled)
                if active:
                    hidden = f'<input type="hidden" name="run" value="{esc(state["run"])}">'
                    action, label = ('resume', 'Resume') if state['state'] == 'paused' else ('pause', 'Pause')
                    controls += self.form('/jobs/' + action, hidden, label)
                    controls += self.form('/jobs/stop', hidden, 'Stop', 'danger')
                content += f'<section class="card"><div class="row"><h2>Backup controls</h2><div class="buttons">{controls}</div></div><p class="muted">Pause suspends local backup work. Stop keeps downloaded files; the run will remain incomplete.</p>'
                if progress:
                    content += f'<h3>{esc(progress.get("account", ""))} · {esc(progress.get("stage", "Working").title())}</h3><p><small>Last update: {esc(time_text(progress.get("updated_at", ""), zone))}</small></p>'
                    stats = []
                    for key, label in (('listed_assets', 'Assets listed'), ('local_files', 'Originals on disk'), ('partial_files', 'Downloads in progress'), ('checked_files', 'File checks completed'), ('verified_files', 'Verified originals')):
                        if key in progress:
                            stats.append(f'{label}: {progress[key]:,}')
                    for key, label in (('local_bytes', 'On disk'), ('partial_bytes', 'Partial downloads'), ('checked_bytes', 'Bytes checked'), ('verified_bytes', 'Verified size')):
                        if key in progress:
                            stats.append(f'{label}: {byte_size(progress[key])}')
                    content += '<p>' + esc(' · '.join(stats)) + '</p><small>Local totals include existing files. Only a verified result confirms integrity. Refresh for updates.</small>'
                content += '</section><section class="card"><h2>Recent backups</h2>'
                for _, started, finished, outcome, summary, notification in rows[:15]:
                    content += f'<div class="history"><div class="row"><strong>{esc(time_text(started, zone))}</strong><span class="badge {esc(outcome)}">{esc(outcome.title())}</span></div>'
                    for result in json.loads(summary):
                        detail = result.get('error') or (f'{result.get("files", 0):,} originals · {byte_size(result.get("bytes", 0))}' if result['status'] == 'verified' else result['status'])
                        content += f'<p class="wrap">{esc(result["account"])}: {esc(detail)}</p>'
                    content += f'<p><small>{esc(notification)} · {"Finished " + esc(time_text(finished, zone)) if finished else "Not finished"}</small></p></div>'
                content += ('<p>No backups yet. Add an account, then start your first backup.</p>' if not rows else '') + '</section>'
            elif route == '/accounts':
                title, subtitle = 'Accounts', 'Manage the accounts included in your local archive.'
                content = ''
                report_state = reporting.read_state(config_dir)
                for account in config['accounts']:
                    name = account['name']
                    verified = last_verified.get(name)
                    last = account_states.get(name)
                    key_path = safe_path(config_dir, account['key_file'])
                    present = key_path.is_file() and not key_path.is_symlink()
                    hidden = f'<input type="hidden" name="name" value="{esc(name)}">'
                    content += f'<section class="card"><div class="row"><h2>{esc(name)}</h2><span class="badge">{"Enabled" if account.get("enabled", True) else "Disabled"}</span></div><p class="wrap">{esc(account["url"])}</p>'
                    content += f'<p>API key: <strong>{"Saved privately" if present else "Missing"}</strong></p>'
                    if verified:
                        content += f'<p>Last verified: {esc(time_text(verified[0], zone))}<br>{verified[1].get("files", 0):,} originals · {byte_size(verified[1].get("bytes", 0))}</p>'
                    else:
                        content += '<p>No verified backup recorded yet.</p>'
                    if last and last[1]['status'] != 'verified':
                        content += f'<p>{esc(last[1].get("error", last[1]["status"]))}</p>'
                    days = reporting.inactivity(config, account, report_state, dt.datetime.now(dt.timezone.utc))
                    if days is not None:
                        content += f'<p class="notice">No new originals recorded for {days} days. Check uploads if new media was expected. File verification is reported separately.</p>'
                    activity_fields = hidden + f'<label>No-new-media warning after days<input type="number" name="days" min="0" max="3650" value="{esc(account.get("no_new_media_days", ""))}" placeholder="Use global setting"></label><p><small>Leave blank to use Settings. Set 0 to turn this warning off for this account.</small></p>'
                    content += '<details class="form-footer"><summary>New-media monitoring</summary>' + self.form('/accounts/activity', activity_fields, 'Save monitoring', disabled=busy) + '</details>'
                    buttons = self.form('/accounts/test', hidden, 'Test connection', disabled=busy)
                    target, label = ('false', 'Disable backups') if account.get('enabled', True) else ('true', 'Enable backups')
                    buttons += self.form('/accounts/enable', hidden + f'<input type="hidden" name="enabled" value="{target}">', label, disabled=busy)
                    content += f'<div class="buttons">{buttons}</div><details class="form-footer"><summary>Replace API key</summary>'
                    content += self.form('/accounts/key', hidden + '<label>New API key<input name="key" type="password" required maxlength="4096" autocomplete="new-password"></label><p><small>The key is never displayed after saving. It must belong to the same Immich account.</small></p>', 'Save replacement key', disabled=busy) + '</details>'
                    content += '<details class="form-footer"><summary>Remove account</summary><p>Remove this account from future backups and remove its saved API key unless another account uses it. Archived photos, videos and backup history are kept. Nothing is deleted from Immich.</p>'
                    confirmation = '<label class="check"><input type="checkbox" name="confirm" value="remove" required>I want to remove this account and keep its archived files.</label>'
                    content += self.form('/accounts/remove', hidden + confirmation, 'Remove account', 'danger', disabled=busy) + '</details></section>'
                if not config['accounts']:
                    content += '<p>No accounts configured. Add an account to back up a library. Existing archives and history are kept.</p>'
                default = config['accounts'][0]['url'] if config['accounts'] else ''
                fields = ('<label for="new-name">Account label</label><input id="new-name" name="name" required maxlength="40" placeholder="John Doe">'
                          f'<label for="new-url">Immich server</label><input id="new-url" name="url" type="url" required value="{esc(default)}" placeholder="https://x.pixelunion.eu" maxlength="2048">'
                          '<label for="new-key">API key</label><input id="new-key" name="key" type="password" required maxlength="4096" autocomplete="new-password">'
                          '<p><small>Use user.read, asset.read and asset.download permissions. Labels allow ASCII letters, numbers, spaces, underscores and hyphens, starting with a letter and without a trailing space. The label becomes the archive folder name.</small></p>')
                content += '<section class="card"><h2>Add account</h2>' + self.form('/accounts/add', fields, 'Add account', 'primary', busy) + '</section>'
                content += '<p class="muted">Disabling an account keeps its key and all existing originals. Removing an account keeps its archives and history. Account changes are unavailable while a backup is active.</p>'
            else:
                title, subtitle = 'Settings', 'Choose when backups run and how results are reported.'
                checked = lambda value: ' checked' if value else ''
                frequency = config.get('schedule_frequency', 'daily')
                choices = ''.join(f'<option value="{value}"{" selected" if frequency == value else ""}>{label}</option>' for value, label in (('daily', 'Daily'), ('weekly', 'Weekly')))
                weekdays = ''.join(f'<label class="check"><input type="checkbox" name="weekday_{day}"{checked(day in config.get("schedule_days", [0]))}>{name}</label>' for day, name in enumerate(WEEKDAYS))
                fields = (f'<p class="muted">{esc(schedule_status)}</p>'
                          f'<label class="check"><input type="checkbox" name="schedule_enabled"{checked(config.get("schedule_enabled", True))}>Enable automatic backups</label>'
                          f'<label for="frequency">Frequency</label><select id="frequency" name="schedule_frequency">{choices}</select>'
                          f'<fieldset id="weekly-days"><legend>Weekly days</legend><p><small>Choose one or more days.</small></p><div class="weekdays">{weekdays}</div></fieldset>'
                          f'<label for="daily">Start time</label><input id="daily" name="daily_at" type="time" required value="{esc(config.get("daily_at", "03:00"))}">'
                          f'<label for="timezone">Time zone</label><input id="timezone" name="timezone" required maxlength="100" value="{esc(config.get("timezone", "UTC"))}">'
                          '<p><small>The scheduler checks every 30 seconds. Earlier backups do not skip a later scheduled time. A run started at or after it counts, including a failed or stopped run. A missed time catches up on the same selected day; missed earlier days are not replayed.</small></p>')
                content = '<section class="card"><h2>Schedule</h2>' + self.form('/settings/save', fields, 'Save settings', 'primary', busy) + '</section>'
                unraid = config.get('unraid', {}).get('enabled')
                delivery = 'Unraid host notifications' if unraid else (config.get('email', {}).get('provider', 'smtp').upper() + ' · inside container' if config.get('email', {}).get('enabled') else 'Not configured')
                content += f'<section class="card"><h2>Notifications</h2><p>Delivery: <strong>{delivery}</strong></p><p class="muted">A successful dispatch does not confirm email receipt. Check that the test arrives.</p>'
                notification_choices = ''.join(f'<option value="{value}"{" selected" if reporting.mode(config) == value else ""}>{label}</option>' for value, label in reporting.MODES.items())
                summary_days = ''.join(f'<option value="{day}"{" selected" if config.get("summary_weekday", 0) == day else ""}>{name}</option>' for day, name in enumerate(WEEKDAYS))
                fields = (f'<label for="notification-mode">Successful backups</label><select id="notification-mode" name="notification_mode">{notification_choices}</select>'
                          '<p><small>Backup failures, interruptions and stopped runs still notify immediately. Weekly summaries cover the preceding week; monthly summaries are sent on the first of the month. Both use the backup time zone. The first summary covers time since enabling it.</small></p>'
                          f'<div id="summary-weekday"><label for="summary-day">Summary weekday</label><select id="summary-day" name="summary_weekday">{summary_days}</select></div>'
                          f'<div id="summary-time"><label for="summary-at">Summary time</label><input id="summary-at" type="time" name="summary_at" required value="{esc(config.get("summary_at", "09:00"))}"></div>'
                          f'<label>No-new-media warning after days<input type="number" name="no_new_media_days" required min="0" max="3650" value="{config.get("no_new_media_days", 0)}"></label>'
                          '<p><small>0 turns this warning off. For example, 30 warns once after 30 days without newly backed-up originals. Each account can override this setting. Quiet libraries may be normal; this warning does not fail a verified backup. New-file counts start with this reporting update.</small></p>')
                if unraid and config['unraid'].get('bridge_version', 1) < 2:
                    content += '<p class="notice">This installation uses the legacy Unraid helper. Configure and test Resend or SMTP below, then activate container email to enable summaries without a host helper.</p>'
                content += self.form('/settings/notifications', fields, 'Save notifications', 'primary', busy)
                next_report = reporting.next_summary(config, dt.datetime.now(dt.timezone.utc))
                if next_report:
                    content += '<p>Next summary: ' + esc(time_text(next_report, zone)) + '. Delivery waits while a backup is active.</p>'
                report_delivery = reporting.read_state(config_dir).get('last_delivery')
                if report_delivery:
                    if not unraid and report_delivery.get('event_id'):
                        from .email_queue import describe as email_description
                        report_delivery['result'] = email_description(config_dir, report_delivery['event_id']) or report_delivery['result']
                    if unraid and report_delivery.get('event_id'):
                        from .unraid import acknowledged
                        if acknowledged(config_dir, report_delivery['event_id']):
                            report_delivery['result'] = 'handed to Unraid (email receipt not confirmed)'
                    content += '<p><small>Last summary or activity dispatch: ' + esc(report_delivery['result']) + ' · ' + esc(time_text(report_delivery['at'], zone)) + '</small></p>'
                content += '<p><small>Reporting requires the app to be running. Use an external monitor to detect an offline server.</small></p>'
                content += self.form('/settings/test-notification' , '', 'Send test notification', disabled=not (unraid or config.get('email', {}).get('enabled'))) + '</section>'
                pending_email = config.get('email_pending')
                email_values = pending_email or config.get('email', {})
                content += '<section class="card"><h2>Email delivery</h2><p>Resend and SMTP send directly from this container. Save settings, send a test, then confirm receipt to activate. Existing delivery continues until activation.</p>'
                for provider, heading in (('resend', 'Resend API'), ('smtp', 'SMTP')):
                    selected = email_values.get('provider', 'smtp') == provider
                    sender = email_values.get('from', '')
                    recipient = email_values.get('to', '')
                    prefix = 'mail-' + provider
                    fields = (f'<input type="hidden" name="provider" value="{provider}">'
                              f'<label for="{prefix}-from">From address</label><input id="{prefix}-from" name="from" type="email" required maxlength="254" value="{esc(sender)}">'
                              f'<label for="{prefix}-to">Recipient address</label><input id="{prefix}-to" name="to" type="email" required maxlength="254" value="{esc(recipient)}">')
                    if provider == 'smtp':
                        fields += (f'<label>SMTP server<input name="host" required maxlength="253" value="{esc(email_values.get("host", "") if selected else "")}" placeholder="smtp.example.com"></label>'
                                   f'<label>Port<input name="port" type="number" min="1" max="65535" required value="{esc(email_values.get("port", 587) if selected else 587)}"></label>'
                                   '<label for="mail-security">Connection security</label><select id="mail-security" name="security">' + ''.join(f'<option value="{v}"{" selected" if email_values.get("security", "starttls") == v else ""}>{label}</option>' for v, label in (('starttls', 'STARTTLS (usually port 587)'), ('tls', 'TLS (usually port 465)'))) + '</select>'
                                   f'<label>Username<input name="username" maxlength="254" autocomplete="username" value="{esc(email_values.get("username", "") if selected else "")}"></label>')
                    fields += f'<label>{"API key" if provider == "resend" else "Password"}<input name="secret" type="password" maxlength="4096" autocomplete="new-password"></label>'
                    fields += '<p><small>Credentials are saved privately and never displayed. Leave blank to keep a saved credential for this provider. A changed SMTP host/login requires its password again.</small></p>'
                    if provider == 'resend':
                        fields += '<p><small>Use a sending-only Resend API key and a From address on your verified domain. Requests go to Resend over HTTPS.</small></p>'
                    opened = ' open' if (selected and email_values.get('enabled')) or (provider == 'resend' and not email_values.get('enabled')) else ''
                    content += f'<details{opened}><summary>{heading}</summary>' + self.form('/settings/email-save', fields, 'Save ' + heading + ' settings', disabled=busy) + '</details>'
                if pending_email:
                    provider = pending_email.get('provider', 'smtp')
                    content += '<p class="notice">Pending email setup: ' + esc(provider.upper()) + ' → ' + esc(pending_email['to']) + '. Activation replaces the current notification backend and migrates its queued messages.</p>'
                    content += self.form('/settings/email-test', '', 'Send email setup test', disabled=busy)
                    if email_settings.tested(config_dir, pending_email):
                        content += self.form('/settings/email-activate', '<label class="check"><input type="checkbox" name="confirm" value="received" required>I received the test email and want to use this delivery method.</label>', 'Activate container email', 'primary', busy)
                if config.get('email', {}).get('managed') and not unraid:
                    root = safe_path(config_dir, 'email-outbox')
                    queued = list(root.glob('*.json'))
                    content += f'<p>Pending emails: {len(queued)}. Delivery runs in the container and retries failures automatically.</p>'
                    content += '<details><summary>Turn off email delivery</summary>' + self.form('/settings/email-disable', '<label class="check"><input type="checkbox" name="confirm" value="disable" required>Turn off email delivery and retain queued messages.</label>', 'Disable email', 'danger', busy) + '</details>'
                    if queued:
                        from .email_queue import describe as email_description
                        content += '<p class="notice">' + esc(email_description(config_dir, queued[0].stem) or 'Delivery status updated; refresh this page') + '</p>'
                content += '</section>'
                content += '<section class="card"><h2>Storage</h2><p>Your archive uses the folder mounted as /backups. Change host storage through your Docker or Unraid settings, preserving the marker and archive metadata.</p></section>'
            refresh_seconds = 5 if busy else (30 if config.get('schedule_enabled', True) and any(a.get('enabled', True) for a in config['accounts']) else None)
            refresh = f'<meta http-equiv="refresh" content="{refresh_seconds};url=/">' if route == '/' and refresh_seconds else ''
            body = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)} · Immich Local Backup</title><style>{CSS}</style>{refresh}</head>'
                    f'<body><div class="shell"><aside><div class="brand">Immich <span>Local Backup</span></div><nav>{tabs}</nav>{self.form("/logout", "", "Sign out", "logout")}</aside><main><h1>{esc(title)}</h1><p class="muted">{esc(subtitle)}</p>{notice}{content}'
                    '<footer>Original-media backup · Keep another copy on separate storage · Trusted LAN or HTTPS access<br>AGPL-3.0-only · <a href="/source.tar.gz">Source code</a> · <a href="/license">License</a></footer></main></div></body></html>').encode()
            self.respond(status, 'text/html; charset=utf-8', body)

        def do_POST(self):
            route = self.path
            if route != '/login' and not self.authorized():
                return
            location = '/setup' if route.startswith('/setup/') else '/accounts' if route.startswith('/accounts/') else '/settings' if route.startswith('/settings/') else '/'
            try:
                if self.headers.get_content_type() != 'application/x-www-form-urlencoded' or self.headers.get('Transfer-Encoding'):
                    self.respond(415, 'text/plain', b'Use a form submission.\n')
                    return
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 16384:
                    self.respond(413, 'text/plain', b'Invalid form size.\n')
                    return
                self.connection.settimeout(10)
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError()
                fields = urllib.parse.parse_qs(raw.decode('utf-8'), keep_blank_values=True, max_num_fields=20)
                if any(len(v) != 1 for v in fields.values()):
                    raise ValueError()
                data = {k: v[0] for k, v in fields.items()}
                origin = self.headers.get('Origin')
                if origin and (urllib.parse.urlsplit(origin).scheme not in ('http', 'https') or urllib.parse.urlsplit(origin).netloc != self.headers.get('Host')):
                    self.respond(403, 'text/plain', b'Cross-origin form rejected.\n')
                    return
                if route == '/login':
                    self.login(data)
                    return
                if not hmac.compare_digest(data.get('csrf', '').encode(), self.csrf.encode()):
                    self.respond(403, 'text/plain', b'Form expired or invalid; refresh and try again.\n')
                    return
                if route == '/logout':
                    sessions.revoke(self.session_id)
                    self.respond(303, 'text/plain', b'', {'Location': '/login', 'Set-Cookie': sessions.cookie('', clear=True)})
                    return
                name = data.get('name', '')
                configured = (config_dir / 'settings.json').exists()
                if not configured and route != '/setup/save':
                    self.respond(409, 'text/plain', b'Complete initial setup first.\n')
                    return
                if route == '/setup/save':
                    if configured:
                        self.respond(409, 'text/plain', b'Setup is already complete; use Accounts.\n')
                        return
                    initialize_web(config_dir, backup_root, name, data.get('url', '').strip(), data.get('key', ''))
                    self.respond(303, 'text/plain', b'', {'Location': '/accounts?message=setup'})
                    return
                if route == '/accounts/add':
                    accounts.add(config_dir, name, data.get('url', '').strip(), data.get('key', ''))
                    code = 'added'
                elif route == '/accounts/key':
                    accounts.replace_key(config_dir, name, data.get('key', ''))
                    code = 'key'
                elif route == '/accounts/enable':
                    if data.get('enabled') not in ('true', 'false'):
                        raise ValueError()
                    accounts.enable(config_dir, name, data['enabled'] == 'true')
                    code = 'enabled'
                elif route == '/accounts/activity':
                    with lock(config_dir):
                        config = load_config(config_dir)
                        account = next((a for a in config['accounts'] if a['name'] == name), None)
                        if account is None:
                            raise BackupError('Account not found')
                        if data.get('days', '') == '':
                            account.pop('no_new_media_days', None)
                        else:
                            account['no_new_media_days'] = int(data['days'])
                        reporting.validate(config)
                        atomic_json(config_dir / 'settings.json', config)
                    code = 'saved'
                elif route == '/accounts/remove':
                    if data.get('confirm') != 'remove':
                        raise BackupError('Confirm account removal; archived files will be kept')
                    accounts.remove(config_dir, name)
                    code = 'removed'
                elif route == '/accounts/test':
                    with lock(config_dir):
                        message = accounts.test(config_dir, name)
                    self.respond(303, 'text/plain', b'', {'Location': location + '?message=connection'})
                    return
                elif route == '/jobs/start':
                    start_backup()
                    code = 'started'
                elif route in ('/jobs/pause', '/jobs/resume', '/jobs/stop'):
                    code = route.rsplit('/', 1)[1]
                    request_control(config_dir, data.get('run', ''), code)
                elif route == '/settings/save':
                    with lock(config_dir):
                        config = load_config(config_dir)
                        daily = data.get('daily_at', '')
                        timezone = data.get('timezone', '').strip()
                        frequency = data.get('schedule_frequency', config.get('schedule_frequency', 'daily'))
                        days = [day for day in range(7) if f'weekday_{day}' in data] if 'schedule_frequency' in data else config.get('schedule_days', [0])
                        config.update(daily_at=daily, timezone=timezone, schedule_enabled='schedule_enabled' in data,
                                      schedule_frequency=frequency, schedule_days=days)
                        validate_schedule(config)
                        atomic_json(config_dir / 'settings.json', config)
                    code = 'saved'
                elif route == '/settings/notifications':
                    with lock(config_dir):
                        config = load_config(config_dir)
                        old_preferences = (reporting.mode(config), config.get('summary_at', '09:00'), config.get('summary_weekday', 0))
                        config.update(notification_mode=data.get('notification_mode'), summary_at=data.get('summary_at', '09:00'),
                                      summary_weekday=int(data.get('summary_weekday', '0')), no_new_media_days=int(data.get('no_new_media_days', '0')))
                        reporting.validate(config)
                        if old_preferences != (reporting.mode(config), config['summary_at'], config['summary_weekday']):
                            config['notification_started_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
                        atomic_json(config_dir / 'settings.json', config)
                    code = 'saved'
                elif route == '/settings/email-save':
                    email_settings.save(config_dir, data)
                    code = 'email_saved'
                elif route == '/settings/email-disable':
                    email_settings.disable(config_dir, data.get('confirm') == 'disable')
                    code = 'email_disabled'
                elif route == '/settings/email-test':
                    email_settings.test(config_dir)
                    code = 'email_test'
                elif route == '/settings/email-activate':
                    email_settings.activate(config_dir, data.get('confirm') == 'received')
                    code = 'email_activated'
                elif route == '/settings/test-notification':
                    result = send(load_config(config_dir), config_dir, 'test notification', 'This is a test; no backup was performed.', kind='test')
                    if result != 'sent' and not result.startswith(('queued for Unraid', 'queued for email')):
                        raise BackupError(result)
                    code = 'test'
                else:
                    self.respond(404, 'text/plain', b'Action not found.\n')
                    return
                self.respond(303, 'text/plain', b'', {'Location': location + '?message=' + code})
            except BackupError as exc:
                # Only application-generated diagnostics, never request bodies/keys.
                if not (config_dir / 'settings.json').exists():
                    self.render_setup(str(exc), error=True, status=409)
                else:
                    self.render(location, str(exc), error=True, status=409)
            except (ValueError, UnicodeError):
                self.respond(400, 'text/plain', b'Invalid form. Refresh and try again.\n')
            except Exception:
                if route == '/login':
                    self.respond(503, 'text/plain', b'Sign in unavailable; try again.\n')
                    return
                if not (config_dir / 'settings.json').exists():
                    self.render_setup('Could not save setup. Check permissions and mounted storage, then retry.', error=True, status=503)
                else:
                    self.render(location, 'Could not complete the action. Check permissions, storage and server connectivity.', error=True, status=503)

        def respond(self, status, content_type, body, headers=None):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'same-origin')
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(address, Handler)
    server.stop_backup = stop_backup
    return server
