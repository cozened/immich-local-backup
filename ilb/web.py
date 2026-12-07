# SPDX-License-Identifier: AGPL-3.0-only
import base64
import contextlib
import datetime as dt
import hmac
import html
import json
import secrets
import threading
import time
import urllib.parse
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import accounts
from .setup import initialize as initialize_web
from .control import job_state, request as request_control
from .notify import send
from .runner import database, load_config, lock, run
from .storage import BackupError, atomic_json, private_text, safe_path


def esc(value):
    return html.escape(str(value), quote=True)


def byte_size(value):
    value = float(value or 0)
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if value < 1024 or unit == 'TiB':
            return f'{value:,.1f} {unit}'
        value /= 1024


def time_text(value, zone='UTC'):
    if not value:
        return 'Not finished'
    try:
        return dt.datetime.fromisoformat(value).astimezone(ZoneInfo(zone)).strftime('%d %b %Y · %H:%M:%S %Z')
    except (ValueError, TypeError):
        return str(value)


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
.badge.verified{background:#25473a;color:#b5edcf}.badge.failed,.badge.interrupted{background:#502e34;color:#ffccd2}.badge.running,.badge.paused{background:#41402a;color:#f5e6a5}
.notice{padding:15px 18px;border:1px solid #45675c;border-radius:9px;background:#20382e;margin:0 0 24px}.error{border-color:#87545c;background:#402b30}
.history{margin-top:12px;padding-top:16px;border-top:1px solid #314147}.history p{margin:6px 0}.pair{display:grid;grid-template-columns:1fr 1fr;gap:20px}.wrap{overflow-wrap:anywhere}
footer{color:#91a8a3;font-size:13px;margin-top:28px}details summary{cursor:pointer;color:#b5d7cc}dl{margin:8px 0}dt{color:#a7bab7;font-size:13px}dd{margin:4px 0 14px}
@media(max-width:760px){.shell{display:block}aside{padding:18px 20px;border-right:0;border-bottom:1px solid #2b393e}.brand{margin:0 0 12px;font-size:18px}.brand span{display:inline}nav{display:flex;gap:8px}nav a{padding:8px}main{padding:25px 18px}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.metric{font-size:22px}.pair{grid-template-columns:1fr}}
'''


def make_server(config_dir, token, address, engine='/usr/local/bin/immich-archiver', source_dir='/usr/share/immich-local-backup', backup_root='/backups', username='backup'):
    config_dir = Path(config_dir)
    failures = {}
    csrf = secrets.token_urlsafe(32)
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
            who = self.client_address[0]
            now = time.monotonic()
            if failures.get(who, (0, 0))[0] >= 10 and now - failures[who][1] < 60:
                self.respond(429, 'text/plain', b'Wait before trying again.\n')
                return False
            valid = False
            try:
                scheme, data = self.headers.get('Authorization', '').split(' ', 1)
                decoded = base64.b64decode(data, validate=True).decode()
                supplied_user, password = decoded.split(':', 1)
                valid = scheme == 'Basic' and hmac.compare_digest(supplied_user.encode(), username.encode()) and hmac.compare_digest(password.encode(), token.encode())
            except (ValueError, UnicodeError):
                pass
            if not valid:
                if len(failures) > 1000:
                    failures.clear()
                count, when = failures.get(who, (0, 0))
                failures[who] = (count + 1 if now - when < 60 else 1, now)
                self.respond(401, 'text/plain', b'', {'WWW-Authenticate': 'Basic realm="Immich Local Backup"'})
                return False
            failures.pop(who, None)
            return True

        def do_GET(self):
            if self.path == '/healthz':
                self.respond(200, 'text/plain', b'alive\n')
                return
            route = urllib.parse.urlsplit(self.path).path
            if route not in ('/', '/accounts', '/settings', '/setup', '/source.tar.gz', '/license'):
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
            if not (config_dir / 'settings.json').exists():
                self.render_setup()
                return
            if route == '/setup':
                self.respond(303, 'text/plain', b'', {'Location': '/accounts'})
                return
            messages = {'saved': 'Settings saved.', 'added': 'Account added. Its key is stored privately.', 'setup': 'Setup complete. Test the connection, then start a supervised backup. Daily scheduling is off until you enable it.',
                        'key': 'API key replaced and account identity checked.', 'enabled': 'Account backup setting updated.',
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
            return (f'<form method="post" action="{action}"><input type="hidden" name="csrf" value="{csrf}">{content}'
                    f'<button class="{style}" type="submit" {"disabled" if disabled else ""}>{label}</button></form>')

        def render_setup(self, message='', error=False, status=200):
            notice = f'<div role="status" class="notice {"error" if error else ""}">{esc(message)}</div>' if message else ''
            fields = ('<label for="setup-name">Account label</label><input id="setup-name" name="name" required pattern="[a-z][a-z0-9_-]{0,39}" maxlength="40" placeholder="For example, tomas">'
                      '<label for="setup-url">Immich server</label><input id="setup-url" name="url" type="url" required value="https://myndir.pixelunion.eu" maxlength="2048">'
                      '<label for="setup-key">API key</label><input id="setup-key" name="key" type="password" required maxlength="4096" autocomplete="new-password">'
                      '<p><small>Use user.read, asset.read and asset.download permissions. Your key is stored privately and is never displayed after saving.</small></p>')
            form = self.form('/setup/save', fields, 'Save first account', 'primary')
            body = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Set up · Immich Local Backup</title><style>{CSS}</style></head>'
                    '<body><div class="shell"><aside><div class="brand">Immich <span>Local Backup</span></div><nav>First-time setup</nav></aside><main><h1>Connect your photo library</h1>'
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
            tabs = ''.join(f'<a href="{path}" class="{"active" if path == route else ""}">{name}</a>' for path, name in (('/', 'Overview'), ('/accounts', 'Accounts'), ('/settings', 'Settings')))
            notice = f'<div role="status" class="notice {"error" if error else ""}">{esc(message)}</div>' if message else ''
            if route == '/':
                title, subtitle = 'Your local photo backup', 'Original photos and videos, backed up from your Immich accounts.'
                enabled = sum(a.get('enabled', True) for a in config['accounts'])
                total_bytes = sum(v[1].get('bytes', 0) for v in last_verified.values())
                total_files = sum(v[1].get('files', 0) for v in last_verified.values())
                status_label = state['state'] if active else (rows[0][3] if rows else 'Ready')
                content = '<div class="grid">' + ''.join(f'<section class="card"><small>{label}</small><div class="metric">{esc(value)}</div></section>' for label, value in (('Backup status', status_label.title()), ('Accounts enabled', f'{enabled} / {len(config["accounts"])}'), ('Last verified originals', f'{total_files:,}'), ('Last verified size', byte_size(total_bytes)))) + '</div>'
                content += '<p class="muted">Accounts: ' + esc(', '.join(a['name'] for a in config['accounts'])) + '</p>'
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
                    buttons = self.form('/accounts/test', hidden, 'Test connection', disabled=busy)
                    target, label = ('false', 'Disable backups') if account.get('enabled', True) else ('true', 'Enable backups')
                    buttons += self.form('/accounts/enable', hidden + f'<input type="hidden" name="enabled" value="{target}">', label, disabled=busy)
                    content += f'<div class="buttons">{buttons}</div><details class="form-footer"><summary>Replace API key</summary>'
                    content += self.form('/accounts/key', hidden + '<label>New API key<input name="key" type="password" required maxlength="4096" autocomplete="new-password"></label><p><small>The key is never displayed after saving. It must belong to the same Immich account.</small></p>', 'Save replacement key', disabled=busy) + '</details></section>'
                default = config['accounts'][0]['url']
                fields = ('<label for="new-name">Account label</label><input id="new-name" name="name" required pattern="[a-z][a-z0-9_-]{0,39}" maxlength="40" placeholder="For example, gigja">'
                          f'<label for="new-url">Immich server</label><input id="new-url" name="url" type="url" required value="{esc(default)}" maxlength="2048">'
                          '<label for="new-key">API key</label><input id="new-key" name="key" type="password" required maxlength="4096" autocomplete="new-password">'
                          '<p><small>Use user.read, asset.read and asset.download permissions. The label becomes the archive folder name.</small></p>')
                content += '<section class="card"><h2>Add account</h2>' + self.form('/accounts/add', fields, 'Add account', 'primary', busy) + '</section>'
                content += '<p class="muted">Disabling an account keeps its key and all existing originals. Account changes are unavailable while a backup is active.</p>'
            else:
                title, subtitle = 'Settings', 'Choose when backups run and how results are reported.'
                checked = lambda value: ' checked' if value else ''
                fields = (f'<label class="check"><input type="checkbox" name="schedule_enabled"{checked(config.get("schedule_enabled", True))}>Enable daily backups</label>'
                          f'<label for="daily">Daily start time</label><input id="daily" name="daily_at" type="time" required value="{esc(config.get("daily_at", "03:00"))}">'
                          f'<label for="timezone">Time zone</label><input id="timezone" name="timezone" required maxlength="100" value="{esc(config.get("timezone", "UTC"))}">'
                          f'<label class="check"><input type="checkbox" name="notify_success"{checked(config.get("notify_success", config.get("unraid", {}).get("notify_success", bool(config.get("unraid", {}).get("enabled")))))}>Notify after successful backups</label>'
                          '<p><small>Enabling the schedule after its start time can run a catch-up backup today. Manual runs count for that day.</small></p>')
                content = '<section class="card"><h2>Schedule</h2>' + self.form('/settings/save', fields, 'Save settings', 'primary', busy) + '</section>'
                unraid = config.get('unraid', {}).get('enabled')
                delivery = 'Unraid host notifications' if unraid else ('App SMTP' if config.get('email', {}).get('enabled') else 'Not configured')
                content += f'<section class="card"><h2>Notifications</h2><p>Delivery: <strong>{delivery}</strong></p><p class="muted">A successful dispatch does not confirm email receipt. Check that the test arrives.</p>'
                content += self.form('/settings/test-notification', '', 'Send test notification', disabled=not (unraid or config.get('email', {}).get('enabled'))) + '</section>'
                content += '<section class="card"><h2>Storage</h2><p>Your archive uses the folder mounted as /backups. Change host storage through your Docker or Unraid settings, preserving the marker and archive metadata.</p></section>'
            refresh = '<meta http-equiv="refresh" content="5;url=/">' if route == '/' and busy else ''
            body = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)} · Immich Local Backup</title><style>{CSS}</style>{refresh}</head>'
                    f'<body><div class="shell"><aside><div class="brand">Immich <span>Local Backup</span></div><nav>{tabs}</nav></aside><main><h1>{esc(title)}</h1><p class="muted">{esc(subtitle)}</p>{notice}{content}'
                    '<footer>Original-media backup · Keep another copy on separate storage · Trusted LAN or HTTPS access<br>AGPL-3.0-only · <a href="/source.tar.gz">Source code</a> · <a href="/license">License</a></footer></main></div></body></html>').encode()
            self.respond(status, 'text/html; charset=utf-8', body)

        def do_POST(self):
            if not self.authorized():
                return
            route = self.path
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
                if not hmac.compare_digest(data.get('csrf', '').encode(), csrf.encode()):
                    self.respond(403, 'text/plain', b'Form expired or invalid; refresh and try again.\n')
                    return
                origin = self.headers.get('Origin')
                if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get('Host'):
                    self.respond(403, 'text/plain', b'Cross-origin form rejected.\n')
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
                        import re
                        daily = data.get('daily_at', '')
                        timezone = data.get('timezone', '').strip()
                        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', daily):
                            raise BackupError('Choose a valid daily start time')
                        try:
                            ZoneInfo(timezone)
                        except (ZoneInfoNotFoundError, ValueError):
                            raise BackupError('Enter a valid time zone, such as Atlantic/Reykjavik') from None
                        config.update(daily_at=daily, timezone=timezone, schedule_enabled='schedule_enabled' in data)
                        config['notify_success'] = 'notify_success' in data
                        config.setdefault('unraid', {})['notify_success'] = config['notify_success']
                        atomic_json(config_dir / 'settings.json', config)
                    code = 'saved'
                elif route == '/settings/test-notification':
                    result = send(load_config(config_dir), config_dir, 'test notification', 'This is a test; no backup was performed.', kind='test')
                    if result != 'sent' and not result.startswith('queued for Unraid'):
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
