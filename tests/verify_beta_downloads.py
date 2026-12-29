#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the deployed Software Centre against APT and the public package pool."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import quote

ENV = {**os.environ, 'LC_ALL': 'C'}


def verify_dependencies(deb, app, directory=None):
    """Inspect control data and the actual ELF without running downloaded code."""
    def field(name):
        return subprocess.check_output(['dpkg-deb', '-f', deb, name],
                                       env=ENV, text=True).strip()

    if field('Package') != app['package'] or field('Version') != app['version']:
        raise ValueError(f"Incorrect package identity for {app['asset']}")
    report = {'package': app['package'], 'version': app['version'],
              'depends': field('Depends'), 'pre_depends': field('Pre-Depends')}
    if app['package'] == 'infiltratoros' or (app['package'] == 'defragmenter' and
            subprocess.run(['dpkg', '--compare-versions', app['version'], 'ge', '1.8.0-319'], env=ENV).returncode == 0):
        required = report['depends'] + ', ' + report['pre_depends']
        if re.search(r'(?:^|[\s,|])(?:util-linux|fdisk)(?:[\s,|:]|$)', required):
            raise ValueError(f"Unexpected partition utility prerequisite in {app['package']}")
    if directory:
        module = deb.with_name('provider.so')
        with subprocess.Popen(['dpkg-deb', '--fsys-tarfile', deb],
                              stdout=subprocess.PIPE, env=ENV) as proc:
            with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
                for member in archive:
                    path = PurePosixPath(member.name)
                    if path.suffix != '.so':
                        continue
                    if (module.exists() or not member.isfile()
                            or path.parent != PurePosixPath(directory)
                            or not 0 < member.size <= 64 * 1024 * 1024):
                        raise ValueError(f"Invalid module layout for {app['package']}")
                    report['module'] = path.name
                    module.write_bytes(archive.extractfile(member).read())
            while proc.stdout.read(65536):
                pass
            if proc.wait() or not module.exists():
                raise ValueError(f"Missing module in {app['package']}")
        dynamic = subprocess.check_output(['readelf', '-dW', module], env=ENV, text=True)
        report['needed'] = sorted(re.findall(r'\(NEEDED\).*?\[([^\]]+)\]', dynamic))
        if dynamic.count('(NEEDED)') != len(report['needed']):
            raise ValueError(f"Unreadable dependencies in {app['package']}")
    print('Beta dependencies ' + json.dumps(report, sort_keys=True), flush=True)


def check_download(app, aptroot, base, directory=None):
    package, version = app['package'], app['version']
    asset = app['asset']
    native_name = (package == 'defragmenter'
                   and re.fullmatch(r'Defragmenter-[0-9.]+-[0-9]+-amd64\.deb', asset)
                   and asset == f'Defragmenter-{version}-amd64.deb')
    if not native_name and not re.fullmatch(r'[a-z0-9][a-z0-9.+~_-]*\.deb', asset):
        raise ValueError(f'Invalid asset for {package}')
    # Use only the beta Packages file fetched by the deployment job.
    policy = subprocess.check_output([
        'apt-cache', '-o', f'Dir::Etc::sourcelist={aptroot}/sources.list',
        '-o', f'Dir::Etc::sourceparts={aptroot}/empty',
        '-o', f'Dir::State::lists={aptroot}/lists',
        '-o', f'Dir::State::status={aptroot}/status',
        '-o', 'Dir::Cache::pkgcache=', '-o', 'Dir::Cache::srcpkgcache=',
        'policy', package], env=ENV, text=True)
    if re.findall(r'^\s*Candidate: (\S+)', policy, re.M) != [version]:
        raise ValueError(f'{package} {version} missing as beta candidate\n{policy}')
    url = f'{base}/pool/main/{quote(asset)}'
    data = subprocess.check_output([
        'curl', '-fsSL', '--retry', '3', '--retry-all-errors', '--max-time', '30',
        '--connect-timeout', '8', '--max-filesize', str(app['download_size']), url], env=ENV)
    if hashlib.sha256(data).hexdigest() != app['sha256']:
        raise ValueError(f'Live package digest mismatch for {asset}')
    with tempfile.TemporaryDirectory() as tmp:
        deb = Path(tmp) / 'candidate.deb'
        deb.write_bytes(data)
        verify_dependencies(deb, app, directory)
    print(f"Verified package bytes {asset} SHA256 {app['sha256']}", flush=True)
    print(f'Beta candidate and download verified for {package} {version}', flush=True)


def main(catalogue, aptroot, base, installer_path):
    apps = json.loads(Path(catalogue).read_text())
    drivers = [app for app in apps if app['package'].startswith('infiltrator-filesystem-')]
    expected = {entry['id'] for entry in json.loads(
        (Path(__file__).resolve().parents[1] / 'catalogue/apps-source.json').read_text())
        if entry['repo'].startswith('Calendar-')}
    calendars = [app for app in apps if app['package'] in expected]
    if not expected or len(calendars) != len(expected) or {app['package'] for app in calendars} != expected:
        raise ValueError('Missing or duplicate calendar provider in live catalogue')
    defragmenter, = [app for app in apps if app['package'] == 'defragmenter']
    installer, = [app for app in apps if app['package'] == 'infiltratoros']
    if not drivers or len({app['package'] for app in drivers}) != len(drivers):
        raise ValueError('Empty or duplicate filesystem catalogue')
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(check_download, app, aptroot, base, 'System/Filesystems')
                for app in drivers]
        jobs += [pool.submit(check_download, app, aptroot, base, 'System/Resources/Calendars')
                 for app in calendars]
        jobs.append(pool.submit(check_download, defragmenter, aptroot, base))
        for job in jobs:
            job.result()
    # The workflow checks the installer bytes and APT upgrade separately.
    deployed = Path(installer_path)
    if hashlib.sha256(deployed.read_bytes()).hexdigest() != installer['sha256']:
        raise ValueError('Software Centre and beta installer disagree')
    verify_dependencies(deployed, installer)
    print(f"Verified live Software Centre and beta APT downloads for InfiltratorOS "
          f"{installer['version']}, Defragmenter {defragmenter['version']}, {len(drivers)} filesystem drivers and {len(calendars)} calendar providers")


if __name__ == '__main__':
    main(*sys.argv[1:])
