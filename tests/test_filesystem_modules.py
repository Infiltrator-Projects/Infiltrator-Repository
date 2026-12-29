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


def check_deb(package, deb, digest):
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
                            or path.parent != PurePosixPath('System/Filesystems')
                            or not 0 < entry.size <= 64 * 1024 * 1024):
                        raise ValueError(f'{package} invalid module {entry.name}')
                    module.write_bytes(archive.extractfile(entry).read())
            while proc.stdout.read(65536):
                pass
            if proc.wait() or not module.exists():
                raise ValueError(f'{package} missing filesystem module')
        check_module(package, module)
        return hashlib.sha256(module.read_bytes()).hexdigest()


def check_public(public):
    # History is retained for rollback. Audit only the selected releases.
    apps = json.loads((public / 'catalogue/apps.json').read_text())
    selected = {a['package']: a for a in apps
                if a.get('package', '').startswith('infiltrator-filesystem-')}
    source = Path(__file__).resolve().parents[1] / 'catalogue/apps-source.json'
    required = {entry['id'] for entry in json.loads(source.read_text())
                if entry['repo'].startswith('Filesystem-') and not entry.get('optional_until_release')}
    if not required or not required.issubset(selected):
        raise ValueError(f'Incomplete Software Centre driver inventory, missing {sorted(required - selected.keys())}')
    index = (public / 'dists/beta/main/binary-amd64/Packages').read_text()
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
        digest = check_deb(name, public / 'pool/main' / asset, fields['SHA256'])
        verified.add(name)
        print(f'Standalone driver {name} {version} SHA256 {digest}', flush=True)
    if verified != selected.keys():
        raise ValueError(f'Missing beta drivers {sorted(selected.keys() - verified)}')
    print(f'Verified {len(verified)} standalone filesystem modules in beta')


if __name__ == '__main__':
    check_public(Path(sys.argv[1]))
