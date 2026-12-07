# SPDX-License-Identifier: AGPL-3.0-only
import base64
import io
import json
import os
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from ilb.storage import atomic_json
from ilb.web import make_server


class SourceOfferTests(unittest.TestCase):
    def test_downloads_require_auth_and_only_serve_fixed_build_artifacts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / 'config'
            source = root / 'source'
            config.mkdir()
            source.mkdir()
            atomic_json(config / 'settings.json', {'accounts': [{'name': 'test', 'url': 'https://example.invalid', 'key_file': 'test.key'}]})
            private = config / 'test.key'
            private.write_text('runtime-private-key')
            private.chmod(0o600)
            (source / 'source.tar.gz').write_bytes(b'fixed-test-source-archive')
            (source / 'LICENSE').write_text('GNU AFFERO GENERAL PUBLIC LICENSE')
            server = make_server(config, 'test-token', ('127.0.0.1', 0), source_dir=source)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                auth = 'Basic ' + base64.b64encode(b'backup:test-token').decode()
                for route in ('/source.tar.gz', '/license'):
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(base + route)
                    self.assertEqual(caught.exception.code, 401)
                    caught.exception.close()
                request = urllib.request.Request(base + '/source.tar.gz', headers={'Authorization': auth})
                with urllib.request.urlopen(request) as response:
                    self.assertEqual(response.read(), b'fixed-test-source-archive')
                    self.assertEqual(response.headers['Content-Type'], 'application/gzip')
                    self.assertIn('attachment;', response.headers['Content-Disposition'])
                request = urllib.request.Request(base + '/license', headers={'Authorization': auth})
                with urllib.request.urlopen(request) as response:
                    self.assertIn(b'GNU AFFERO', response.read())
                request = urllib.request.Request(base + '/', headers={'Authorization': auth})
                with urllib.request.urlopen(request) as response:
                    body = response.read()
                    self.assertIn(b'href="/source.tar.gz"', body)
                    self.assertIn(b'AGPL-3.0-only', body)
                    self.assertNotIn(b'runtime-private-key', body)
                request = urllib.request.Request(base + '/source.tar.gz/../test.key', headers={'Authorization': auth})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request)
                self.assertEqual(caught.exception.code, 404)
                caught.exception.close()
                (source / 'source.tar.gz').unlink()
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(urllib.request.Request(base + '/source.tar.gz', headers={'Authorization': auth}))
                self.assertEqual(caught.exception.code, 503)
                self.assertNotIn(b'runtime-private-key', caught.exception.read())
                caught.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    @unittest.skipUnless(os.environ.get('ILB_TEST_SOURCE') == 'yes', 'Run with the final built source archive')
    def test_packaged_source_matches_running_code_and_contains_no_runtime_files(self):
        archive = Path('/usr/share/immich-local-backup/source.tar.gz')
        with tarfile.open(archive, 'r:gz') as source:
            members = source.getmembers()
            names = {member.name for member in members}
            prefix = 'immich-local-backup/'
            allowed = {'LICENSE', 'NOTICE.md', 'README.md', 'Dockerfile', 'compose.yaml', '.dockerignore', '.gitignore', '.github', 'ilb', 'packaging', 'engine', 'tests', 'docs', 'upstream'}
            for member in members:
                self.assertTrue(member.name == 'immich-local-backup' or member.name.startswith(prefix))
                relative = member.name[len(prefix):]
                if relative:
                    self.assertIn(relative.split('/')[0], allowed)
                self.assertNotIn('__pycache__', member.name)
                self.assertFalse(member.name.endswith('.key'))
            for path in Path('/app/ilb').glob('*.py'):
                self.assertEqual(source.extractfile(prefix + 'ilb/' + path.name).read(), path.read_bytes())
            self.assertEqual(source.extractfile(prefix + 'LICENSE').read(), Path('/usr/share/immich-local-backup/LICENSE').read_bytes())
            self.assertIn(prefix + 'upstream/immich-archiver/go.mod', names)
            self.assertIn(prefix + 'upstream/immich-archiver/LICENSE', names)
            self.assertIn(prefix + 'engine/hardening.patch', names)
            self.assertIn(prefix + 'packaging/unraid-test.sh', names)
