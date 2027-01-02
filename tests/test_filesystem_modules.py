#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the actual current filesystem packages without loading their code."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile

ENV = {**os.environ, 'LC_ALL': 'C'}


def command(*args):
    return subprocess.check_output(args, text=True, env=ENV)


def check_module(package, module):
    header = command('readelf', '-hW', module)
    dynamic = command('readelf', '-dW', module)
    sections = command('readelf', '-SW', module)
    relocations = command('readelf', '-rW', module)
    imports = command('nm', '-Du', module).strip()
    exports = command('nm', '-D', '--defined-only', '--format=posix', module)
    if ('ELF64' not in header or 'X86-64' not in header or 'DYN (' not in header
            or '(NEEDED)' in dynamic or '(SONAME)' in dynamic or imports
            or '.infiltrator_boot' in sections
            or [s.split()[0] for s in exports.splitlines() if s.strip()]
            != ['infiltrator_filesystem_api_v2']):
        raise ValueError(f'{package} must provide a single standalone Common V2 ELF')
    for kind in re.findall(r'\bR_X86_64_\w+', relocations):
        if kind != 'R_X86_64_RELATIVE':
            raise ValueError(f'{package} has unsupported relocation {kind}')


def check_deb(package, deb, digest, installed_path):
    expected = PurePosixPath(installed_path).relative_to('/')
    if expected.parent != PurePosixPath('System/Libraries/Filesystems') or expected.suffix != '.so':
        raise ValueError(f'Invalid filesystem catalogue path for {package}')
    if hashlib.sha256(deb.read_bytes()).hexdigest() != digest:
        raise ValueError(f'{package} package hash differs from the beta index')
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / 'driver.so'
        # Read the only module into a private file. Never run package scripts
        # or extract archive paths and symlinks into the publisher workspace.
        with subprocess.Popen(['dpkg-deb', '--fsys-tarfile', deb],
                              stdout=subprocess.PIPE, env=ENV) as proc:
            with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
                for entry in archive:
                    path = PurePosixPath(entry.name)
                    if path.suffix != '.so':
                        continue
                    if (module.exists() or not entry.isfile()
                            or path != expected
                            or not 0 < entry.size <= 64 * 1024 * 1024):
                        raise ValueError(f'{package} invalid module {entry.name}')
                    module.write_bytes(archive.extractfile(entry).read())
            while proc.stdout.read(65536):
                pass
            if proc.wait() or not module.exists():
                raise ValueError(f'{package} missing filesystem module')
        check_module(package, module)
        return hashlib.sha256(module.read_bytes()).hexdigest()


def check_handbooks(public, apps, definitions, index):
    """A handbook has one PDF. It cannot replace a driver or add an ELF file."""
    required = {a['id']: a for a in definitions if a.get('documentation_only')}
    selected = [a for a in apps if a['package'].startswith('infiltrator-manual-')]
    if len(selected) != len(required) or {a['package'] for a in selected} != required.keys():
        raise ValueError('The documentation catalogue and required manuals differ')
    for app in selected:
        package = app['package']
        record = required[package]
        repo = record['repo']
        asset = app['asset']
        version = app['version']
        if (not re.fullmatch(r'Filesystem-[A-Za-z0-9-]+', repo)
                or package != 'infiltrator-manual-' + repo[11:].lower()
                or app['repo'] != repo or app['architecture'] != 'all'
                or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version)
                or asset != f'{package}_{version}_all.deb'):
            raise ValueError(f'Incorrect handbook identity for {package}')
        expected = 'System/Resources/Manuals/Filesystems/' + repo[11:].replace('-', ' ') + '.pdf'
        if record['installed_path'] != '/' + expected:
            raise ValueError(f'Unexpected handbook location for {repo}')
        matches = []
        for stanza in index.split('\n\n'):
            fields = dict(s.split(': ', 1) for s in stanza.splitlines()
                          if ': ' in s and not s.startswith((' ', '\t')))
            if fields.get('Package') == package and fields.get('Version') == version:
                matches.append(fields)
        fields, = matches
        path = public / 'pool/main' / asset
        if (fields['Architecture'] != 'all'
                or fields['Filename'].removeprefix('./') != f'pool/main/{asset}'
                or fields['SHA256'] != app['sha256']
                or hashlib.sha256(path.read_bytes()).hexdigest() != fields['SHA256']
                or command('dpkg-deb', '-f', path, 'Section').strip() != 'doc'):
            raise ValueError(f'Handbook index disagrees with the package for {package}')
        with subprocess.Popen(['dpkg-deb', '--fsys-tarfile', path], stdout=subprocess.PIPE) as proc:
            found = 0
            with tarfile.open(fileobj=proc.stdout, mode='r|') as contents:
                for item in contents:
                    if item.isdir():
                        continue
                    if (not item.isfile() or item.mode & 0o111
                            or item.name.removeprefix('./') != expected
                            or contents.extractfile(item).read(5) != b'%PDF-'):
                        raise ValueError(f'Unexpected content in {package}')
                    found += 1
            proc.stdout.read()
            if proc.wait() or found != 1:
                raise ValueError(f'Expected exactly one PDF in {package}')
    print(f'Verified {len(required)} offline filesystem handbooks in beta')


def check_public(public):
    # History is retained for rollback. Audit only the selected releases.
    apps = json.loads((public / 'catalogue/apps.json').read_text())
    source = Path(__file__).resolve().parents[1] / 'catalogue/apps-source.json'
    definitions = json.loads(source.read_text())
    drivers = {e['id']: e['installed_path'] for e in definitions if e['repo'].startswith('Filesystem-')
               and not e.get('documentation_only')}
    selected = {a['package']: a for a in apps if a['package'] in drivers}
    required = {entry['id'] for entry in definitions
                if entry['repo'].startswith('Filesystem-') and not entry.get('documentation_only')
                and not entry.get('optional_until_release')}
    if not required or not required.issubset(selected):
        raise ValueError(f'Incomplete Software Centre driver inventory, missing {sorted(required - selected.keys())}')
    index = (public / 'dists/beta/main/binary-amd64/Packages').read_text()
    check_handbooks(public, apps, definitions, index)
    verified = set()
    for stanza in index.split('\n\n'):
        fields = dict(s.split(': ', 1) for s in stanza.splitlines()
                      if ': ' in s and not s.startswith((' ', '\t')))
        name = fields.get('Package')
        if name not in selected:
            continue
        app = selected[name]
        version = fields['Version']
        if version != app['version']:
            subprocess.run(['dpkg', '--compare-versions', version, 'lt', app['version']],
                           check=True, env=ENV)
            continue
        asset = app['asset']
        if (name in verified or fields['Architecture'] != 'amd64'
                or not re.fullmatch(r'[a-z0-9][a-z0-9.+~_-]*\.deb', asset)
                or fields['Filename'].removeprefix('./') != f'pool/main/{asset}'
                or fields['SHA256'] != app['sha256']):
            raise ValueError(f'Index and catalogue disagree for {name} {version}')
        digest = check_deb(name, public / 'pool/main' / asset, fields['SHA256'], drivers[name])
        verified.add(name)
        print(f'Standalone driver {name} {version} SHA256 {digest}', flush=True)
    if verified != selected.keys():
        raise ValueError(f'Missing beta drivers {sorted(selected.keys() - verified)}')
    print(f'Verified {len(verified)} standalone filesystem modules in beta')


if __name__ == '__main__':
    check_public(Path(sys.argv[1]))
