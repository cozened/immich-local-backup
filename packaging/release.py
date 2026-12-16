#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Prepare public source/template repos and publish a tested version + beta image.

No network mutation occurs in prepare. Publish is an explicit external operation
and requires an existing Docker registry login; secrets are never script arguments.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
FILES = ('LICENSE', 'NOTICE.md', 'README.md', 'Dockerfile', 'compose.yaml', '.dockerignore', '.gitignore')
DIRECTORIES = ('ilb', 'packaging', 'tests', 'docs', '.github')


def owner(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,38}', value):
        raise ValueError('Use an account/organisation name, not a URL or token')
    return value


def image_reference(value):
    if not re.fullmatch(r'[a-z0-9][a-z0-9.:-]*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+', value) or ':' in value.rsplit('/', 1)[1] or '@' in value:
        raise ValueError('Use a lowercase fully qualified image repository without a tag, digest or credentials')
    return value


def version(value):
    if not re.fullmatch(r'0\.\d+\.\d+-beta\.\d+', value):
        raise ValueError('Use a unique beta version such as 0.1.0-beta.1')
    return value


def xml_write(root, target):
    ET.indent(root, space='  ')
    ET.ElementTree(root).write(target, encoding='utf-8', xml_declaration=True)


def field(root, name, value):
    node = root.find(name)
    if node is None:
        node = ET.SubElement(root, name)
    node.text = value


def prepare(destination, codeberg_owner, image, release_version, github_owner=None, template_repo='immich-local-backup-unraid'):
    if codeberg_owner:
        owner(codeberg_owner)
    elif not github_owner:
        raise ValueError('Choose a GitHub owner')
    image_reference(image)
    version(release_version)
    if github_owner:
        owner(github_owner)
    owner(template_repo)
    destination = Path(destination)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError('Select an empty output directory; existing release files are not overwritten')
    github_primary = not codeberg_owner
    source = destination / ('github' if github_primary else 'codeberg')
    source.mkdir(parents=True, exist_ok=True)
    for filename in FILES:
        shutil.copy2(ROOT / filename, source / filename)
    for directory in DIRECTORIES:
        shutil.copytree(ROOT / directory, source / directory, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    # Explicit engine inputs only; never copy investigation checkouts or local files.
    (source / 'engine').mkdir()
    for filename in ('ARCHIVER-LICENSE', 'hardening.patch', 'hardening_test.go'):
        shutil.copy2(ROOT / 'engine' / filename, source / 'engine' / filename)
    project = f'https://github.com/{github_owner}/immich-local-backup' if github_primary else f'https://codeberg.org/{codeberg_owner}/immich-local-backup'
    raw = f'https://raw.githubusercontent.com/{github_owner}/immich-local-backup/main' if github_primary else project + '/raw/branch/main'
    template = ET.parse(ROOT / 'packaging/unraid-native.xml').getroot()
    field(template, 'Repository', image + ':beta')
    field(template, 'Project', project)
    field(template, 'Support', project + '/issues')
    field(template, 'License', project + ('/blob/main/LICENSE' if github_primary else '/src/branch/main/LICENSE'))
    field(template, 'Registry', 'https://hub.docker.com/r/' + image.removeprefix('docker.io/') if image.startswith('docker.io/') else 'https://' + image.split('/')[0])
    field(template, 'Icon', raw + '/packaging/icon.png')
    field(template, 'TemplateURL', raw + '/packaging/unraid-native.xml')
    xml_write(template, source / 'packaging/unraid-native.xml')
    readme = (source / 'README.md').read_text().replace('See [validation results](docs/VALIDATION.md), [testing plan](TESTING.md), [API research](API-RESEARCH.md), and [initial investigation](INVESTIGATION.md).', 'See [validation results](docs/VALIDATION.md), [web setup](docs/GUI.md), and [release instructions](docs/RELEASING.md).')
    (source / 'README.md').write_text(readme)
    if github_primary:
        profile = ET.Element('CommunityApplications')
        field(profile, 'Profile', 'Immich Local Backup beta: verified local archives of remote Immich originals.')
        field(profile, 'WebPage', project)
        field(profile, 'Icon', raw + '/packaging/icon.png')
        xml_write(profile, source / 'ca_profile.xml')
    elif github_owner:
        mirror = destination / 'unraid-templates'
        mirror.mkdir()
        raw = f'https://raw.githubusercontent.com/{github_owner}/{template_repo}/main'
        field(template, 'TemplateURL', raw + '/immich-local-backup.xml')
        field(template, 'Icon', raw + '/icon.png')
        xml_write(template, mirror / 'immich-local-backup.xml')
        profile = ET.Element('CommunityApplications')
        field(profile, 'Profile', 'Immich Local Backup beta: verified local archives of remote Immich originals. Source and support are maintained on Codeberg.')
        field(profile, 'WebPage', project)
        field(profile, 'Icon', raw + '/icon.png')
        xml_write(profile, mirror / 'ca_profile.xml')
        shutil.copy2(ROOT / 'packaging/icon.svg', mirror / 'icon.svg')
        shutil.copy2(ROOT / 'packaging/icon.png', mirror / 'icon.png')
        shutil.copy2(ROOT / 'LICENSE', mirror / 'LICENSE')
        (mirror / 'README.md').write_text(f'# Immich Local Backup — Unraid template\n\nSource and support: {project}\n\nBeta channel: `{image}:beta`. Submit this public template repository to https://ca.unraid.net/submit after publishing and testing the image. Catalog review is external; these files do not create an approved listing.\n')
    manifest = {'source_directory': source.name, 'source_url': project, 'image': image, 'version': release_version, 'channel': 'beta', 'platform': 'linux/amd64'}
    (destination / 'release.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return manifest


def verify(manifest_file, execute=subprocess.run):
    manifest_file = Path(manifest_file).resolve()
    manifest = json.loads(manifest_file.read_text())
    image, release_version = image_reference(manifest['image']), version(manifest['version'])
    source = (manifest_file.parent / manifest['source_directory']).resolve()
    if not source.is_relative_to(manifest_file.parent) or not (source / 'Dockerfile').is_file():
        raise ValueError('Invalid prepared source directory')
    source_url = manifest['source_url']
    if not re.fullmatch(r'https://(?:codeberg.org|github.com)/[A-Za-z0-9_.-]+/immich-local-backup', source_url):
        raise ValueError('Invalid source URL')
    def command(*args):
        execute(list(args), check=True)
    tagged = f'{image}:{release_version}'
    command('docker', 'build', '--platform', 'linux/amd64', '--build-arg', 'APP_VERSION=' + release_version, '--build-arg', 'SOURCE_URL=' + source_url, '-t', tagged, str(source))
    mount = f'type=bind,src={source},dst=/app,readonly'
    # Source-only disposable tests: avoid relabeling the checkout on SELinux hosts.
    command('docker', 'run', '--rm', '--network', 'none', '--security-opt', 'label=disable', '--user', '1000:1000', '--mount', mount, '-e', 'ILB_TEST_ENGINE=/usr/local/bin/immich-archiver', '-e', 'ILB_TEST_SOURCE=yes', '--entrypoint', 'python', tagged, '-m', 'unittest', 'discover', '-q')
    command('docker', 'run', '--rm', '--network', 'none', '--security-opt', 'label=disable', '--user', '0:0', '--mount', mount, '-e', 'ILB_TEST_INSTALLER=yes', '-e', 'ILB_TEST_BOOTSTRAP=yes', '--entrypoint', 'python', tagged, '-m', 'unittest', 'tests.test_unraid_cleanup', 'tests.test_bootstrap', '-q')
    command(sys.executable, str(source / 'tests/native_smoke.py'), '--image', tagged, '--disposable')
    command(sys.executable, str(source / 'tests/native_smoke.py'), '--image', tagged, '--disposable', '--auto-login')
    return manifest


def publish(manifest_file, execute=subprocess.run):
    manifest = verify(manifest_file, execute=execute)
    image, release_version = manifest['image'], manifest['version']
    tagged = f'{image}:{release_version}'
    def command(*args):
        execute(list(args), check=True)
    command('docker', 'tag', tagged, image + ':beta')
    command('docker', 'push', tagged)
    command('docker', 'push', image + ':beta')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    prep = sub.add_parser('prepare')
    prep.add_argument('--codeberg-owner', help='Optional legacy Codeberg source/mirror mode')
    prep.add_argument('--image', required=True)
    prep.add_argument('--version', default='0.1.0-beta.1')
    prep.add_argument('--github-owner')
    prep.add_argument('--template-repo', default='immich-local-backup-unraid')
    prep.add_argument('--output', type=Path, default=ROOT / 'dist/release')
    push = sub.add_parser('publish')
    push.add_argument('manifest', type=Path)
    check = sub.add_parser('verify')
    check.add_argument('manifest', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'prepare':
            result = prepare(args.output, args.codeberg_owner, args.image, args.version, args.github_owner, args.template_repo)
            print('Prepared source and Unraid template. Nothing published. Manifest:', args.output / 'release.json')
        elif args.command == 'verify':
            result = verify(args.manifest)
            print('Image built and tested. Nothing published:', result['image'], result['version'])
        else:
            result = publish(args.manifest)
            print('Published tested version and beta channel:', result['image'], result['version'])
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, 'Release preparation/publication failed; check inputs or the failed Docker step. No later step was run.\n')


if __name__ == '__main__':
    main()
