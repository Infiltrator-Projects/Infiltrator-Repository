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
SOURCE = json.loads((Path(__file__).resolve().parents[1] / 'catalogue/apps-source.json').read_text())
LAYOUT = {item['id']: PurePosixPath(item['installed_path']).relative_to('/')
          for item in SOURCE if 'installed_path' in item}
STORAGE = ('expansion', 'filesystem', 'dos')
TEMPORAL = ('System/Libraries/Calendars', 'System/Libraries/Clocks')
FILE_TYPES = {f'System/Libraries/{kind}' for kind in
              ('Images', 'Video', 'Audio', 'Archives', 'Documents')}


def native_packages(apps):
    """Every configured path needs an unambiguous owner in the current index."""
    current = {a['package']: a for a in apps if a['package'] in LAYOUT}
    if (len(LAYOUT) != len(set(LAYOUT.values())) or current.keys() != LAYOUT.keys()
            or len(current) != sum(a['package'] in LAYOUT for a in apps)):
        raise ValueError(f'Incomplete or ambiguous native layout: {sorted(LAYOUT.keys() - current.keys())}')
    return current


def check_program(deb, name):
    target = LAYOUT[name]
    matches = 0
    with subprocess.Popen(['dpkg-deb', '--fsys-tarfile', deb],
                          stdout=subprocess.PIPE, env=ENV) as proc:
        with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
            for entry in archive:
                if PurePosixPath(entry.name) == target:
                    if not entry.isfile() or not entry.size or not entry.mode & 0o111:
                        raise ValueError(f'Invalid program in {name}: {entry.name}')
                    matches += 1
        while proc.stdout.read(65536):
            pass
        if proc.wait() or matches != 1:
            raise ValueError(f'Expected exactly one executable {target} in {name}')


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
    if directory and (report['depends'] or report['pre_depends']):
        raise ValueError(f'Unexpected provider dependency in {name}')
    if name in ('image-viewer', 'infiltratoros') or name.startswith('image-'):
        choices = ', '.join([report['depends'], report['pre_depends'], field('Recommends'),
                             field('Suggests'), field('Enhances')])
        references = set(re.findall(r'(?<![\w.+-])(?:image-viewer|asl|gadtools|intuition|graphics|(?:infiltrator-)?image-[\w.+-]+)(?![\w.+-])', choices))
        if references:
            raise ValueError(f'Unexpected install relationship for {name}: {sorted(references)}')
    desktop = name in ('calendar', 'image-viewer')
    if name in LAYOUT and LAYOUT[name].parent == PurePosixPath('Programs') and not desktop:
        check_program(deb, name)
    temporal = app['package'] == 'calendar' or directory in TEMPORAL
    if temporal or app['package'] == 'infiltratoros':
        required = report['depends'] + ', ' + report['pre_depends']
        if re.search(r'(?:^|[\s,|])(?:libicu[\w.+-]*|icu-devtools)(?:[\s,|:]|$)', required):
            raise ValueError(f"Unexpected ICU prerequisite in {app['package']}")
    if name in STORAGE:
        directory = 'System/Libraries'
    if directory or desktop:
        targets = {
            'calendar': {PurePosixPath('usr/lib/x86_64-linux-gnu/libcalendar.so.0.0.0'),
                         LAYOUT['calendar']},
            'image-viewer': {LAYOUT['image-viewer']},
        }.get(app['package'], set())
        found = {}
        with subprocess.Popen(['dpkg-deb', '--fsys-tarfile', deb],
                              stdout=subprocess.PIPE, env=ENV) as proc:
            with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
                for member in archive:
                    path = PurePosixPath(member.name)
                    if desktop:
                        if path not in targets:
                            continue
                        if path == LAYOUT[name] and not member.mode & 0o111:
                            raise ValueError(f'{path} is not executable')
                    elif path.suffix != '.so':
                        continue
                    elif found or path.parent != PurePosixPath(directory) or path != LAYOUT[name]:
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
            if directory in FILE_TYPES and needed:
                raise ValueError(f"Unexpected library dependency in {app['package']}")
            if temporal and (any(name.startswith('libicu') for name in needed)
                             or re.search(rb'libicu\w*\.so|ucal_open|udat_format', binary.read_bytes())):
                raise ValueError(f"Unexpected ICU reference in {app['package']} {path}")
            libraries.update(needed)
        if name in STORAGE:
            registry = re.search(r'(?:^|,)\s*filesystem\s*\(>=\s*[^)]+\)\s*(?:,|$)', report['depends'])
            if (name == 'dos') != ('Filesystem.so' in libraries) or (name == 'dos') != bool(registry):
                raise ValueError(f'Unexpected registry linkage or package dependency in {name}')
        report['needed'] = sorted(libraries)
        if desktop:
            report['binaries'] = sorted(str(path) for path in found)
        else:
            report['module'] = next(iter(found)).name
    print(label + ' dependencies ' + json.dumps(report, sort_keys=True), flush=True)


def valid_asset(app):
    package, version = app['package'], app['version']
    asset = app['asset']
    native_name = (package == 'defragmenter'
                   and re.fullmatch(r'Defragmenter-[0-9.]+-[0-9]+-amd64\.deb', asset)
                   and asset == f'Defragmenter-{version}-amd64.deb')
    return native_name or bool(re.fullmatch(r'[a-z0-9][a-z0-9.+~_-]*\.deb', asset))


def check_download(app, aptroot, base, directory=None):
    package, version = app['package'], app['version']
    asset = app['asset']
    if not valid_asset(app):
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
    source = SOURCE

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
    viewer, = [app for app in apps if app['package'] == 'image-viewer']
    files = [('System/Libraries/' + folder, providers(prefix))
             for prefix, folder in (('Image-', 'Images'), ('Video-', 'Video'), ('Audio-', 'Audio'),
                                    ('Archive-', 'Archives'), ('Document-', 'Documents'))]
    repositories = {entry['id']: entry['repo'] for entry in source if not entry.get('documentation_only')}
    return calendar, calendars, clocks, viewer, files, repositories


def verify_defragmenter_libraries(native, depends):
    """Check the versions required by the actual candidate, including native upgrades."""
    for package in (*STORAGE, 'intuition', 'graphics', 'gadtools', 'asl'):
        constraint = re.search(r'(?:^|,)\s*' + re.escape(package) +
                               r'\s*\(>=\s*([^\s)]+)\)\s*(?=,|$)', depends)
        if not constraint:
            continue
        required = constraint.group(1)
        offered = native[package]['version']
        if subprocess.run(['dpkg', '--compare-versions', offered, 'ge', required], env=ENV).returncode:
            raise ValueError(f'Defragmenter needs {package} >= {required}, beta offers {offered}')
        print(f"Defragmenter dependency verified: {package} {offered}", flush=True)


def check_staged(root):
    """Reject a regression before publishing it to APT or the desktop catalogue."""
    apps = json.loads((root / 'catalogue/apps.json').read_text())
    releases = json.loads((root / 'catalogue/native-installers-v3.json').read_text())['releases']
    calendar, calendars, clocks, viewer, files, repositories = provider_apps(apps)
    installer, = [app for app in apps if app['package'] == 'infiltratoros']
    subprocess.run(['dpkg', '--compare-versions', installer['version'], 'ge', '1.0.193'], check=True)
    native = native_packages(apps)
    storage = [native[name] for name in STORAGE]
    programs = [app for name, app in native.items()
                if LAYOUT[name].parent == PurePosixPath('Programs') and name not in ('calendar', 'image-viewer')]
    for directory, packages in ((None, [calendar, installer, viewer, *programs, *storage]),
                                ('System/Libraries/Calendars', calendars),
                                ('System/Libraries/Clocks', clocks), *files):
        for app in packages:
            asset = app['asset']
            if not valid_asset(app):
                raise ValueError(f'Invalid staged asset: {asset}')
            deb = root / 'pool/main' / asset
            data = deb.read_bytes()
            if hashlib.sha256(data).hexdigest() != app['sha256']:
                raise ValueError(f'Staged package digest mismatch for {asset}')
            if directory in TEMPORAL:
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
                if app['package'] == 'defragmenter':
                    depends = subprocess.check_output(['dpkg-deb', '-f', candidate, 'Depends'],
                                                      env=ENV, text=True).strip()
                    verify_defragmenter_libraries(native, depends)
    print(f"Verified Calendar, InfiltratorOS {installer['version']}, three storage libraries, Image Viewer, "
          f"{sum(len(group) for _, group in files)} file providers and "
          f"{len(calendars) + len(clocks)} calendar and clock providers before deployment")


def main(catalogue, aptroot, base, installer_path):
    apps = json.loads(Path(catalogue).read_text())
    calendar, calendars, clocks, viewer, files, repositories = provider_apps(apps)
    drivers = [app for app in apps if repositories.get(app['package'], '').startswith('Filesystem-')]
    native = native_packages(apps)
    defragmenter = native['defragmenter']
    installer, = [app for app in apps if app['package'] == 'infiltratoros']
    if not drivers or len({app['package'] for app in drivers}) != len(drivers):
        raise ValueError('Empty or duplicate filesystem catalogue')
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(check_download, app, aptroot, base, 'System/Libraries/Filesystems')
                for app in drivers]
        jobs += [pool.submit(check_download, app, aptroot, base, 'System/Libraries/Calendars')
                 for app in calendars]
        jobs += [pool.submit(check_download, app, aptroot, base, 'System/Libraries/Clocks')
                 for app in clocks]
        jobs += [pool.submit(check_download, app, aptroot, base, directory)
                 for directory, group in files for app in group]
        providers = {app['package'] for app in drivers + calendars + clocks}
        providers.update(app['package'] for _, group in files for app in group)
        for name, app in native.items():
            if name not in providers:
                jobs.append(pool.submit(check_download, app, aptroot, base))
        if len(jobs) != len(native):
            raise ValueError('Live checks do not cover the entire native catalogue')
        for job in jobs:
            job.result()
    # The workflow checks the installer bytes and APT upgrade separately.
    deployed = Path(installer_path)
    if hashlib.sha256(deployed.read_bytes()).hexdigest() != installer['sha256']:
        raise ValueError('Software Centre and beta installer disagree')
    verify_dependencies(deployed, installer)
    print(f"Verified package bytes {installer['asset']} SHA256 {installer['sha256']}", flush=True)
    print(f"Verified {len(native)} live packages and the beta APT installer for InfiltratorOS "
          f"{installer['version']}, Defragmenter {defragmenter['version']}, {len(drivers)} filesystem drivers, "
          f"Calendar {calendar['version']}, {len(calendars)} calendar providers, {len(clocks)} clocks, "
          f"Image Viewer {viewer['version']} and {sum(len(group) for _, group in files)} file providers")


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--staged':
        check_staged(Path(sys.argv[2]))
    else:
        main(*sys.argv[1:])
