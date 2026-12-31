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


def verify_dependencies(deb, app, directory=None, label='Beta'):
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
    name = app['package']
    if name in ('image-viewer', 'infiltratoros', 'infiltrator-file-requester') or name.startswith('infiltrator-image-'):
        choices = ', '.join([report['depends'], report['pre_depends'], field('Recommends'),
                             field('Suggests'), field('Enhances')])
        references = set(re.findall(r'(?<![\w.+-])(?:image-viewer|infiltrator-file-requester|infiltrator-image-[\w.+-]+)(?![\w.+-])', choices))
        if references:
            raise ValueError(f'Unexpected install relationship for {name}: {sorted(references)}')
    desktop = app['package'] in ('calendar', 'image-viewer')
    temporal = app['package'] == 'calendar' or directory in ('System/Resources/Calendars', 'System/Resources/Clocks')
    if temporal or app['package'] == 'infiltratoros':
        required = report['depends'] + ', ' + report['pre_depends']
        if re.search(r'(?:^|[\s,|])(?:libicu[\w.+-]*|icu-devtools)(?:[\s,|:]|$)', required):
            raise ValueError(f"Unexpected ICU prerequisite in {app['package']}")
    if directory or desktop:
        targets = {
            'calendar': {PurePosixPath('usr/lib/x86_64-linux-gnu/libcalendar.so.0.0.0'),
                         PurePosixPath('usr/libexec/calendar-about')},
            'image-viewer': {PurePosixPath('Programs/image-viewer')},
        }.get(app['package'], set())
        found = {}
        with subprocess.Popen(['dpkg-deb', '--fsys-tarfile', deb],
                              stdout=subprocess.PIPE, env=ENV) as proc:
            with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
                for member in archive:
                    path = PurePosixPath(member.name)
                    if app['package'] == 'image-viewer' and path.name == 'FileRequester.so':
                        raise ValueError('Only the FileRequester package may install its library')
                    if desktop:
                        if path not in targets:
                            continue
                        if app['package'] == 'image-viewer' and not member.mode & 0o111:
                            raise ValueError('Image Viewer is not executable')
                    elif path.suffix != '.so':
                        continue
                    elif found or path.parent != PurePosixPath(directory):
                        raise ValueError(f"Invalid module layout for {app['package']}")
                    if (path in found or not member.isfile()
                            or not 0 < member.size <= 64 * 1024 * 1024):
                        raise ValueError(f"Invalid binary in {app['package']}")
                    # Never extract a path supplied by the package.
                    binary = deb.with_name(f'payload-{len(found)}')
                    binary.write_bytes(archive.extractfile(member).read())
                    found[path] = binary
            while proc.stdout.read(65536):
                pass
            if proc.wait() or not found or (desktop and set(found) != targets):
                raise ValueError(f"Missing binary in {app['package']}")
        libraries = set()
        for path, binary in found.items():
            dynamic = subprocess.check_output(['readelf', '-dW', binary], env=ENV, text=True)
            needed = re.findall(r'\(NEEDED\).*?\[([^\]]+)\]', dynamic)
            if dynamic.count('(NEEDED)') != len(needed):
                raise ValueError(f"Unreadable dependencies in {app['package']}")
            if app['package'] == 'image-viewer' and 'FileRequester.so' in needed:
                raise ValueError('Image Viewer must load the requester on demand')
            if directory == 'System/Libraries':
                if path.name != 'FileRequester.so' or set(needed) - {
                        'libc.so.6', 'libgcc_s.so.1', 'libstdc++.so.6', 'libm.so.6'}:
                    raise ValueError('Unexpected FileRequester filename or runtime dependency')
                symbols = subprocess.check_output(
                    ['nm', '-D', '--defined-only', binary], env=ENV, text=True)
                if not any(line.endswith(' T infiltratr_file_requester_v1')
                           for line in symbols.splitlines()):
                    raise ValueError('Missing FileRequester v1 entry point')
            if directory and directory.startswith('System/Resources/DataTypes/'):
                expected = 'sample-' + app['package'].removeprefix('infiltrator-') + '.so'
                if path.name != expected or needed:
                    raise ValueError(f"Unexpected module or library dependency in {app['package']}")
            if temporal and (any(name.startswith('libicu') for name in needed)
                             or re.search(rb'libicu\w*\.so|ucal_open|udat_format', binary.read_bytes())):
                raise ValueError(f"Unexpected ICU reference in {app['package']} {path}")
            libraries.update(needed)
        report['needed'] = sorted(libraries)
        if desktop:
            report['binaries'] = sorted(str(path) for path in found)
        else:
            report['module'] = next(iter(found)).name
    print(label + ' dependencies ' + json.dumps(report, sort_keys=True), flush=True)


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


def provider_apps(apps):
    source = json.loads(
        (Path(__file__).resolve().parents[1] / 'catalogue/apps-source.json').read_text())

    def providers(prefix):
        expected = {entry['id'] for entry in source if entry['repo'].startswith(prefix)
                    and entry['id'] != 'image-viewer'}
        selected = [app for app in apps if app['package'] in expected]
        if (not expected or len(selected) != len(expected)
                or {app['package'] for app in selected} != expected):
            raise ValueError(f'Missing or duplicate {prefix}provider in live catalogue')
        return selected

    calendars = providers('Calendar-')
    clocks = providers('Clock-')
    calendar, = [app for app in apps if app['package'] == 'calendar']
    requester, = [app for app in apps if app['package'] == 'infiltrator-file-requester']
    viewer, = [app for app in apps if app['package'] == 'image-viewer']
    files = [('System/Resources/DataTypes/' + folder, providers(prefix))
             for prefix, folder in (('Image-', 'Images'), ('Video-', 'Video'), ('Audio-', 'Audio'),
                                    ('Archive-', 'Archives'), ('Document-', 'Documents'))]
    return calendar, calendars, clocks, viewer, requester, files, {entry['id']: entry['repo'] for entry in source}


def check_staged(root):
    """Reject a regression before publishing it to APT or the desktop catalogue."""
    apps = json.loads((root / 'catalogue/apps.json').read_text())
    releases = json.loads((root / 'catalogue/native-installers-v3.json').read_text())['releases']
    calendar, calendars, clocks, viewer, requester, files, repositories = provider_apps(apps)
    installer, = [app for app in apps if app['package'] == 'infiltratoros']
    subprocess.run(['dpkg', '--compare-versions', installer['version'], 'ge', '1.0.181'], check=True)
    for directory, packages in ((None, [calendar, installer, viewer]),
                                ('System/Libraries', [requester]),
                                ('System/Resources/Calendars', calendars),
                                ('System/Resources/Clocks', clocks), *files):
        for app in packages:
            asset = app['asset']
            if not re.fullmatch(r'[a-z0-9][a-z0-9.+~_-]*\.deb', asset):
                raise ValueError(f'Invalid staged asset: {asset}')
            deb = root / 'pool/main' / asset
            data = deb.read_bytes()
            if hashlib.sha256(data).hexdigest() != app['sha256']:
                raise ValueError(f'Staged package digest mismatch for {asset}')
            if directory in ('System/Resources/Calendars', 'System/Resources/Clocks'):
                release = releases[repositories[app['package']]]
                matching = [a['digest'] for a in release['assets'] if a['name'] == asset]
                if (release['tag_name'] != 'v' + app['version']
                        or matching != ['sha256:' + app['sha256']]):
                    raise ValueError(f'Native release differs from APT for {asset}')
            # Keep extracted files outside the public repository.
            with tempfile.TemporaryDirectory() as tmp:
                candidate = Path(tmp) / 'candidate.deb'
                candidate.write_bytes(data)
                verify_dependencies(candidate, app, directory, label='Staged')
    print(f"Verified Calendar, InfiltratorOS {installer['version']}, FileRequester, Image Viewer, "
          f"{sum(len(group) for _, group in files)} file providers and "
          f"{len(calendars) + len(clocks)} calendar and clock providers before deployment")


def main(catalogue, aptroot, base, installer_path):
    apps = json.loads(Path(catalogue).read_text())
    drivers = [app for app in apps if app['package'].startswith('infiltrator-filesystem-')]
    calendar, calendars, clocks, viewer, requester, files, _ = provider_apps(apps)
    defragmenter, = [app for app in apps if app['package'] == 'defragmenter']
    installer, = [app for app in apps if app['package'] == 'infiltratoros']
    if not drivers or len({app['package'] for app in drivers}) != len(drivers):
        raise ValueError('Empty or duplicate filesystem catalogue')
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(check_download, app, aptroot, base, 'System/Filesystems')
                for app in drivers]
        jobs += [pool.submit(check_download, app, aptroot, base, 'System/Resources/Calendars')
                 for app in calendars]
        jobs += [pool.submit(check_download, app, aptroot, base, 'System/Resources/Clocks')
                 for app in clocks]
        jobs += [pool.submit(check_download, app, aptroot, base, directory)
                 for directory, group in files for app in group]
        jobs.append(pool.submit(check_download, requester, aptroot, base, 'System/Libraries'))
        jobs.append(pool.submit(check_download, viewer, aptroot, base))
        jobs.append(pool.submit(check_download, calendar, aptroot, base))
        jobs.append(pool.submit(check_download, defragmenter, aptroot, base))
        for job in jobs:
            job.result()
    # The workflow checks the installer bytes and APT upgrade separately.
    deployed = Path(installer_path)
    if hashlib.sha256(deployed.read_bytes()).hexdigest() != installer['sha256']:
        raise ValueError('Software Centre and beta installer disagree')
    verify_dependencies(deployed, installer)
    print(f"Verified live Software Centre and beta APT downloads for InfiltratorOS "
          f"{installer['version']}, Defragmenter {defragmenter['version']}, {len(drivers)} filesystem drivers, "
          f"Calendar {calendar['version']}, {len(calendars)} calendar providers, {len(clocks)} clocks, "
          f"FileRequester {requester['version']}, Image Viewer {viewer['version']} and {sum(len(group) for _, group in files)} file providers")


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--staged':
        check_staged(Path(sys.argv[2]))
    else:
        main(*sys.argv[1:])
