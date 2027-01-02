# SPDX-License-Identifier: GPL-3.0-or-later
"""Use the pinned catalogue, without fetching a moving release or rebuilding a driver."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

from test_filesystem_modules import check_deb

releases = json.loads(Path('catalogue/native-installers-v4.json').read_text())['releases']
expected = {e['repo']: e for e in json.loads(Path('catalogue/apps-source.json').read_text())
            if e['repo'].startswith('Filesystem-') and not e.get('documentation_only')}
if not expected or expected.keys() != {k for k in releases if k.startswith('Filesystem-')}:
    raise ValueError('Incomplete provider catalogue')
modules = Path('modules')
modules.mkdir()
for name in sorted(expected):
    release = releases[name]
    asset, = [a for a in release['assets'] if a['name'].endswith('_amd64.deb')]
    url = 'https://github.com/Infiltrator-Projects/{}/releases/download/{}/{}'.format(
        name, release['tag_name'], asset['name'])
    if (asset['browser_download_url'] != url or release['draft'] or release['prerelease']
            or not re.fullmatch('sha256:[0-9a-f]{64}', asset['digest'])):
        raise ValueError(name)
    with tempfile.TemporaryDirectory() as root:
        deb = Path(root) / 'release.deb'
        subprocess.run(['curl', '--proto', '=https', '--retry', '3', '--max-time', '60',
                        '-fsSL', '-o', deb, url], check=True)
        record = expected[name]
        digest = check_deb(name, deb, asset['digest'][7:], record['installed_path'])
        subprocess.run(['dpkg-deb', '-x', deb, root], check=True)
        driver = Path(root) / Path(record['installed_path']).relative_to('/')
        ident = record['format_id']
        module = modules / (ident + '.so')
        if module.exists() or not re.fullmatch('[a-z0-9_-]+', ident):
            raise ValueError(ident)
        data = driver.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest or data.count(b'\x7fELF') != 1:
            raise ValueError(f'{name} single ELF check failed')
        module.write_bytes(data)
    disassembly = subprocess.check_output(['objdump', '-d', module], text=True)
    if re.search(r'\t(?:syscall|sysenter|int\s+\$0x80)\b|%[xyz]mm[0-9]+|%st\(|%mm[0-9]+|%k[0-7]([,\s]|$)', disassembly):
        raise ValueError(f'{name} unexpected system call or extended register use')
    print(name, release['tag_name'], digest, flush=True)
    for tester in ('./hosted', './boot-reader'):
        subprocess.run([tester, module, ident], check=True, timeout=15)
        if hashlib.sha256(module.read_bytes()).hexdigest() != digest:
            raise ValueError(f'{name} changed during testing')
print(f'Both loaders accepted all {len(expected)} released modules')
