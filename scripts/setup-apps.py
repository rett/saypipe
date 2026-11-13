#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# saypipe-app-setup: declarative, per-user application provisioning.
"""Apply app profiles locally or send a self-contained setup over SSH."""
import argparse
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

BUNDLED_PROFILES = globals().get('BUNDLED_PROFILES')
ENVIRONMENT_VALUES = {
    'GSK_RENDERER': {'cairo', 'gl', 'opengl', 'vulkan'},
    'GDK_BACKEND': {'wayland', 'x11'},
    'QT_QPA_PLATFORM': {'wayland', 'xcb'},
    'QT_QUICK_BACKEND': {'software', 'opengl'},
    'GTK_USE_PORTAL': {'0', '1'},
    'MOZ_ENABLE_WAYLAND': {'0', '1'},
    'ELECTRON_OZONE_PLATFORM_HINT': {'auto', 'wayland', 'x11'},
}
ASSOCIATION_SECTIONS = {'Default Applications', 'Added Associations', 'Removed Associations'}



def command(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def atomic_write(path, data, mode=0o600):
    if path.is_symlink():
        raise ValueError('refusing to replace symlink: ' + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate(profile):
    allowed = {'managed_by', 'schema', 'id', 'description', 'default', 'desktop_id', 'packages',
               'environment', 'direct_launch', 'default_mime_types'}
    if not isinstance(profile, dict) or set(profile) - allowed:
        raise ValueError('profile has unknown fields or is not an object')
    if type(profile.get('schema')) is not int or profile.get('schema') != 1 or not isinstance(profile.get('id'), str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]*', profile.get('id', '')):
        raise ValueError('invalid profile schema or id')
    if not isinstance(profile.get('desktop_id'), str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]*\.desktop', profile['desktop_id']):
        raise ValueError('invalid desktop id')
    for key in ('default', 'direct_launch', 'default_mime_types'):
        if type(profile.get(key, False)) is not bool:
            raise ValueError('profile ' + key + ' must be a boolean')
    packages = profile.get('packages', {})
    if not isinstance(packages, dict):
        raise ValueError('packages must map package managers to lists')
    for manager, names in packages.items():
        if manager not in ('apt-get', 'pacman', 'dnf', 'yum', 'zypper', 'apk', 'pkg'):
            raise ValueError('unsupported package manager: ' + manager)
        if not isinstance(names, list) or not names:
            raise ValueError('package list must be nonempty')
        for name in names:
            pattern = r'[a-z0-9][a-z0-9+.-]*' if manager == 'apt-get' else r'[A-Za-z0-9][A-Za-z0-9+_.-]*'
            if (not isinstance(name, str) or not re.fullmatch(pattern, name)
                    or (manager == 'apt-get' and name.endswith(('-', '+')))):
                raise ValueError('invalid package name')
    environment = profile.get('environment', {})
    if not isinstance(environment, dict):
        raise ValueError('environment must be an object')
    for key, value in environment.items():
        if key not in ENVIRONMENT_VALUES or not isinstance(value, str) or value not in ENVIRONMENT_VALUES[key]:
            raise ValueError('unsupported environment assignment: ' + key)
    return profile


def load_profiles(directory):
    profiles = BUNDLED_PROFILES
    if profiles is None:
        profiles = [json.loads(p.read_text()) for p in sorted(directory.glob('*.json'))]
    result = [validate(p) for p in profiles]
    ids = [p['id'] for p in result]
    desktops = [p['desktop_id'] for p in result]
    if len(set(ids)) != len(ids) or len(set(desktops)) != len(desktops):
        raise ValueError('profile ids and desktop ids must be unique')
    if not result:
        raise ValueError('no app profiles found')
    return result


def package_manager():
    if sys.platform.startswith('freebsd') and shutil.which('pkg'):
        return 'pkg'
    return next((m for m in ('apt-get', 'dnf', 'yum', 'zypper', 'pacman', 'apk') if shutil.which(m)), None)


def package_installed(manager, name):
    queries = {'apt-get': ['dpkg-query', '-W', '-f=${Status}', name],
               'pacman': ['pacman', '-Q', name], 'dnf': ['rpm', '-q', name],
               'yum': ['rpm', '-q', name], 'zypper': ['rpm', '-q', name],
               'apk': ['apk', 'info', '-e', name], 'pkg': ['pkg', 'info', '-e', name]}
    result = subprocess.run(queries[manager], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return result.returncode == 0 and (manager != 'apt-get' or result.stdout == 'install ok installed')


def package_event(event):
    state = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 'saypipe/apps'
    path = state / 'package-events.jsonl'
    if path.is_symlink():
        raise ValueError('refusing package journal symlink')
    with path.open('a') as out:
        os.chmod(path, 0o600)
        out.write(json.dumps(event) + '\n')
        out.flush()
        os.fsync(out.fileno())


def install_packages(manager, names):
    switches = {'apt-get': ['install', '-y', '--no-remove'], 'dnf': ['install', '-y', '--setopt=obsoletes=0'],
                'yum': ['install', '-y', '--setopt=obsoletes=0'], 'pacman': ['-S', '--needed', '--noconfirm'],
                'zypper': ['--non-interactive', 'install', '--no-force-resolution'], 'apk': ['add'], 'pkg': ['install', '-y', '-U']}
    missing = [name for name in names if not package_installed(manager, name)]
    if not missing:
        return
    prefix = []
    if os.geteuid() != 0:
        if shutil.which('sudo'):
            prefix = ['sudo', '-n']
        elif shutil.which('doas'):
            prefix = ['doas', '-n']
        else:
            raise ValueError('install packages as administrator first: ' + ' '.join(names))
    package_event({'phase': 'planned', 'manager': manager, 'requested': names, 'missing': missing})
    result = subprocess.run(prefix + [manager] + switches[manager] + ['--'] + missing)
    added = [name for name in missing if package_installed(manager, name)]
    package_event({'phase': 'finished', 'manager': manager, 'requested': names,
                   'newly_installed': added, 'exit': result.returncode})
    result.check_returncode()
    if added:
        print('INSTALLED: ' + ' '.join(added), flush=True)


def desktop_source(desktop_id):
    directories = os.environ.get('XDG_DATA_DIRS', '/usr/local/share:/usr/share').split(':')
    for directory in directories:
        if not directory or not Path(directory).is_absolute():
            continue
        path = Path(directory) / 'applications' / desktop_id
        if path.is_file():
            return path
    return None


def desktop_values(text):
    values = {}
    active = False
    for line in text.splitlines():
        if line.startswith('['):
            active = line == '[Desktop Entry]'
        elif active and '=' in line and not line.startswith('#'):
            key, value = line.split('=', 1)
            values[key] = value
    return values


def render_desktop(text, profile):
    values = desktop_values(text)
    executable = values.get('Exec', '')
    if not executable:
        raise ValueError('desktop launcher has no Exec command')
    # Resolve a plain program name, preserving the desktop file's argument syntax.
    first, separator, rest = executable.partition(' ')
    if re.fullmatch(r'[A-Za-z0-9_./+-]+', first):
        binary = shutil.which(first)
        if binary and ' ' not in binary:
            executable = binary + separator + rest
    environment = profile.get('environment', {})
    if environment:
        assignments = ['{}={}'.format(k, v) for k, v in sorted(environment.items())]
        executable = '/usr/bin/env ' + ' '.join(assignments) + ' ' + executable
    replacements = {'Exec': executable}
    if profile.get('direct_launch'):
        replacements['DBusActivatable'] = 'false'
    lines = []
    active = False
    for line in text.splitlines():
        if line.startswith('['):
            if active:
                lines.extend(k + '=' + v for k, v in replacements.items())
                replacements.clear()
            active = line == '[Desktop Entry]'
        key = line.split('=', 1)[0]
        if active and key in replacements:
            line = key + '=' + replacements.pop(key)
        lines.append(line)
    lines.extend(k + '=' + v for k, v in replacements.items())
    mimes = []
    if profile.get('default_mime_types'):
        mimes = [m for m in values.get('MimeType', '').split(';') if m]
        if not mimes or any(not re.fullmatch(r'[A-Za-z0-9.+_-]+/[A-Za-z0-9.+_-]+', m) for m in mimes):
            raise ValueError('invalid or missing desktop MIME types')
    return ('\n'.join(lines) + '\n').encode(), list(dict.fromkeys(mimes))


def mime_default(mime):
    return subprocess.check_output(['xdg-mime', 'query', 'default', mime], text=True).strip()


def association_files():
    config = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config')))
    data = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share')))
    paths = set()
    for directory in (config, data / 'applications'):
        paths.add(directory / 'mimeapps.list')
        paths.update(directory.glob('*mimeapps.list'))
        for desktop in os.environ.get('XDG_CURRENT_DESKTOP', '').lower().split(':'):
            if re.fullmatch(r'[a-z0-9_-]+', desktop):
                paths.add(directory / (desktop + '-mimeapps.list'))
    return sorted(paths)


def association_snapshot(mimes):
    snapshot = {}
    for path in association_files():
        values = {section: {mime: None for mime in mimes} for section in ASSOCIATION_SECTIONS}
        section = ''
        if path.exists():
            for line in path.read_text().splitlines():
                if line.startswith('[') and line.endswith(']'):
                    section = line[1:-1]
                elif section in values and '=' in line:
                    key, value = line.split('=', 1)
                    if key in mimes:
                        values[section][key] = value
        snapshot[str(path)] = values
    return snapshot


def restore_associations(before, written):
    # Touch only entries still equal to what this setup wrote. Other MIME types,
    # sections and subsequent user edits survive restoration.
    current = association_snapshot({mime for sections in written.values()
                                    for values in sections.values() for mime in values})
    for filename, sections in written.items():
        path = Path(filename)
        changes = {}
        for section, values in sections.items():
            for mime, value in values.items():
                old = before.get(filename, {}).get(section, {}).get(mime)
                now = current.get(filename, {}).get(section, {}).get(mime)
                if value != old and now == value:
                    changes[(section, mime)] = old
        if not changes or not path.exists():
            continue
        text = path.read_text()
        lines = []
        section = ''
        def insert_missing(group):
            for key in list(changes):
                if key[0] == group:
                    value = changes.pop(key)
                    if value is not None:
                        lines.append(key[1] + '=' + value)
        for line in text.splitlines():
            if line.startswith('[') and line.endswith(']'):
                insert_missing(section)
                section = line[1:-1]
            key = (section, line.split('=', 1)[0])
            if key in changes:
                value = changes.pop(key)
                if value is None:
                    continue
                line = key[1] + '=' + value
            lines.append(line)
        insert_missing(section)
        for group in sorted({key[0] for key, value in changes.items() if value is not None}):
            lines.append('[' + group + ']')
            insert_missing(group)
        atomic_write(path, ('\n'.join(lines) + '\n').encode(), path.stat().st_mode & 0o777)


def prepare_profile(profile, check):
    manager = package_manager()
    source = desktop_source(profile['desktop_id'])
    if not source or not shutil.which('xdg-mime'):
        packages = profile.get('packages', {}).get(manager)
        if not packages:
            print('SKIP {}: no package mapping for {}'.format(profile['id'], manager or 'this platform'))
            return None
        if check:
            print('MISSING ' + profile['id'])
            return None
        print('INSTALL {}: {} {}'.format(profile['id'], manager, ' '.join(packages)), flush=True)
        install_packages(manager, packages)
        source = desktop_source(profile['desktop_id'])
        if not source:
            raise ValueError('package did not provide ' + profile['desktop_id'])
    if not shutil.which('xdg-mime'):
        raise ValueError('xdg-mime is required (install xdg-utils)')
    return render_desktop(source.read_text(), profile)


def active_owners():
    state = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 'saypipe/apps'
    mimes, desktops = {}, {}
    for path in sorted(state.glob('*.json')):
        record = json.loads(path.read_text())
        if not isinstance(record, dict) or not isinstance(record.get('desktop_id'), str):
            raise ValueError('invalid app ownership record: ' + str(path))
        desktop = record['desktop_id']
        if desktop in desktops and desktops[desktop] != path.stem:
            raise ValueError('conflicting recorded launcher owners: ' + desktop)
        desktops[desktop] = path.stem
        for mime in record.get('managed_mime_types', record.get('previous_defaults', {})):
            if mime in mimes and mimes[mime] != path.stem:
                raise ValueError('conflicting recorded MIME owners; restore the most recently applied profile first')
            mimes[mime] = path.stem
    return mimes, desktops


def record_association_writes(record, before, after, recovering=False):
    changed = {}
    baseline = record.setdefault('restore_baseline', json.loads(json.dumps(record['previous_associations'])))
    desktop_id = record['desktop_id']
    for filename, sections in after.items():
        for section, values in sections.items():
            for mime, value in values.items():
                old = before.get(filename, {}).get(section, {}).get(mime)
                if value == old:
                    continue
                if recovering:
                    old_tokens = {v for v in (old or '').split(';') if v}
                    tokens = {v for v in (value or '').split(';') if v}
                    if section == 'Default Applications':
                        expected = {desktop_id}
                    elif section == 'Added Associations':
                        expected = old_tokens | {desktop_id}
                    else:
                        expected = old_tokens - {desktop_id}
                    if tokens != expected:
                        continue  # An intervening edit does not become our property.
                prior = record.get('written_associations', {}).get(filename, {}).get(section, {}).get(mime)
                if old != prior or mime not in baseline.get(filename, {}).get(section, {}):
                    baseline.setdefault(filename, {}).setdefault(section, {})[mime] = old
                record.setdefault('written_associations', {}).setdefault(filename, {}).setdefault(section, {})[mime] = value
                changed.setdefault(filename, {}).setdefault(section, {})[mime] = value
    return changed


def recover_pending_associations(record):
    pending = record.pop('pending_mime', None)
    if pending:
        record_association_writes(record, record.pop('pending_before'), association_snapshot([pending]), recovering=True)


def prepare_profiles(profiles, check):
    plans = []
    owners, desktop_owners = active_owners()
    for profile in profiles:
        other = desktop_owners.get(profile['desktop_id'])
        if other is not None and other != profile['id']:
            raise ValueError('desktop launcher belongs to active profile ' + other)
        desktop_owners[profile['desktop_id']] = profile['id']
        plan = prepare_profile(profile, check)
        if plan:
            for mime in plan[1]:
                if mime in owners and owners[mime] != profile['id']:
                    raise ValueError('conflicting MIME profiles for {}: {} and {}'.format(mime, owners[mime], profile['id']))
                owners[mime] = profile['id']
        plans.append((profile, plan))
    return plans


def apply_profile(profile, check, plan):
    desired, mimes = plan
    data = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share')))
    state = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 'saypipe/apps'
    target = data / 'applications' / profile['desktop_id']
    if target.is_symlink():
        raise ValueError('refusing desktop symlink: ' + str(target))
    previous = target.read_bytes() if target.exists() else None
    previous_mode = target.stat().st_mode & 0o777 if target.exists() else 0o644
    current_defaults = {m: mime_default(m) for m in mimes}
    if check:
        good = previous == desired and all(v == profile['desktop_id'] for v in current_defaults.values())
        print(('READY ' if good else 'DRIFT ') + profile['id'])
        return good
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    record_path = state / (profile['id'] + '.json')
    record = json.loads(record_path.read_text()) if record_path.exists() else None
    if record is not None and (not isinstance(record, dict) or record.get('desktop_id') != profile['desktop_id']):
        raise ValueError('invalid state or changed desktop id; restore the old profile before reusing its id')
    if record and record.get('restoring'):
        raise ValueError('finish interrupted restoration before reapplying ' + profile['id'])
    if record and previous is None and not record.get('pending_sha256'):
        raise ValueError('missing desktop override preserved: ' + str(target))
    if record and previous is not None and previous != desired:
        accepted = {record.get('sha256'), record.get('pending_sha256')}
        if record.get('pending_sha256') and not record.get('sha256') and record.get('previous_desktop') is not None:
            accepted.add(digest(base64.b64decode(record['previous_desktop'])))
        if digest(previous) not in accepted:
            raise ValueError('custom desktop override preserved: ' + str(target))
    if record and record.get('sha256') and not record.get('pending_sha256'):
        for mime in record.get('managed_mime_types', []):
            if mime in current_defaults and current_defaults[mime] != profile['desktop_id']:
                raise ValueError('custom MIME default preserved: ' + mime)
    if record and record.get('pending_sha256'):
        for mime, current in current_defaults.items():
            if current not in (profile['desktop_id'], record['previous_defaults'].get(mime)):
                raise ValueError('custom MIME default preserved during recovery: ' + mime)
    if record is None and previous is not None and previous != desired:
        print('BACKUP existing user launcher: ' + str(target), flush=True)
    if record and record.get('pending_mime'):
        recover_pending_associations(record)
        atomic_write(record_path, (json.dumps(record, indent=2) + '\n').encode())
    before_associations = association_snapshot(mimes)
    if mimes:
        for filename in before_associations:
            if Path(filename).is_symlink():
                raise ValueError('refusing MIME association symlink: ' + filename)
    written_associations = {}
    if record is None:
        record = {'desktop_id': profile['desktop_id'], 'previous_defaults': current_defaults,
                  'previous_desktop': base64.b64encode(previous).decode() if previous is not None else None,
                  'previous_mode': previous_mode}
    for mime, old in current_defaults.items():
        record['previous_defaults'].setdefault(mime, old)
    record['managed_mime_types'] = list(dict.fromkeys(record.get('managed_mime_types', []) + mimes))
    for filename, sections in before_associations.items():
        for section, values in sections.items():
            stored = record.setdefault('previous_associations', {}).setdefault(filename, {}).setdefault(section, {})
            for mime, value in values.items():
                stored.setdefault(mime, value)
    rollback_record = json.loads(json.dumps(record))
    record['pending_sha256'] = digest(desired)
    # Record the original associations before mutation; retained across retries/upgrades.
    atomic_write(record_path, (json.dumps(record, indent=2) + '\n').encode())
    print('APPLY {}: launcher {}, {} MIME defaults'.format(profile['id'], target, len(mimes)), flush=True)
    try:
        atomic_write(target, desired, previous_mode)
        for mime, old in current_defaults.items():
            if old != profile['desktop_id']:
                record['pending_mime'] = mime
                record['pending_before'] = association_snapshot([mime])
                atomic_write(record_path, (json.dumps(record, indent=2) + '\n').encode())
                try:
                    command(['xdg-mime', 'default', profile['desktop_id'], mime])
                finally:
                    changes = record_association_writes(record, record['pending_before'], association_snapshot([mime]))
                    for filename, sections in changes.items():
                        for section, values in sections.items():
                            written_associations.setdefault(filename, {}).setdefault(section, {}).update(values)
                    record.pop('pending_mime', None)
                    record.pop('pending_before', None)
                    atomic_write(record_path, (json.dumps(record, indent=2) + '\n').encode())
        if any(mime_default(m) != profile['desktop_id'] for m in mimes):
            raise ValueError('image default verification failed')
        if shutil.which('update-desktop-database'):
            command(['update-desktop-database', str(target.parent)])
    except Exception:
        if previous is None:
            target.unlink(missing_ok=True)
        else:
            atomic_write(target, previous, previous_mode)
        restore_associations(before_associations, written_associations)
        if rollback_record.get('sha256') or rollback_record.get('pending_sha256'):
            atomic_write(record_path, (json.dumps(rollback_record, indent=2) + '\n').encode())
        else:
            archive_record(record_path, 'rolled-back')
        raise
    record['sha256'] = digest(desired)
    record.pop('pending_sha256', None)
    atomic_write(record_path, (json.dumps(record, indent=2) + '\n').encode())
    print('READY ' + profile['id'])
    return True


def archive_record(path, kind):
    fd, archive = tempfile.mkstemp(prefix=path.stem + '.' + kind + '-', dir=str(path.parent))
    os.close(fd)
    os.replace(path, archive)


def restore_profile(state, name):
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', name):
        raise ValueError('invalid profile id')
    record_path = state / (name + '.json')
    if not record_path.exists() and not record_path.is_symlink():
        print('No managed profile: ' + name)
        return
    record = json.loads(record_path.read_text())
    for other_path in state.glob('*.json'):
        if other_path == record_path:
            continue
        other = json.loads(other_path.read_text())
        overlapping = set(record.get('managed_mime_types', [])) & set(other.get('previous_defaults', {}))
        if any(other['previous_defaults'][mime] == record['desktop_id'] for mime in overlapping):
            raise ValueError('restore dependent profile ' + other_path.stem + ' before ' + name)
    desktop_id = record['desktop_id']
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]*\.desktop', desktop_id):
        raise ValueError('invalid recorded desktop id')
    target = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share'))) / 'applications' / desktop_id
    if target.is_symlink():
        raise ValueError('desktop symlink preserved: ' + str(target))
    current = target.read_bytes() if target.exists() else None
    original = base64.b64decode(record['previous_desktop']) if record['previous_desktop'] is not None else None
    accepted = {record.get('sha256'), record.get('pending_sha256')}
    managed = current is not None and digest(current) in accepted
    restored = (record.get('restoring') or record.get('pending_sha256')) and current == original
    if not managed and not restored:
        raise ValueError('custom or missing desktop launcher preserved: ' + str(target))
    if 'previous_associations' not in record:
        raise ValueError('older setup record lacks association backups; restore from its previous_defaults manually')
    recover_pending_associations(record)
    record['restoring'] = True
    record.pop('pending_sha256', None)
    if current is not None:
        record['sha256'] = digest(current)
    atomic_write(record_path, (json.dumps(record, indent=2) + '\n').encode())
    restore_associations(record.get('restore_baseline', record['previous_associations']), record.get('written_associations', {}))
    if original is None:
        target.unlink(missing_ok=True)
    else:
        atomic_write(target, original, record.get('previous_mode', 0o644))
    if shutil.which('update-desktop-database'):
        command(['update-desktop-database', str(target.parent)])
    archive_record(record_path, 'restored')
    print('RESTORED ' + name + ' (packages retained)')


BOOTSTRAP = '''set -eu
if ! command -v python3 >/dev/null 2>&1; then
    if [ "$(id -u)" = 0 ]; then set --; else
        if command -v sudo >/dev/null 2>&1; then set -- sudo -n
        elif command -v doas >/dev/null 2>&1; then set -- doas -n
        else echo "saypipe: install Python 3 on the host first" >&2; exit 1; fi
    fi
    if command -v apt-get >/dev/null 2>&1; then "$@" apt-get install -y --no-remove -- python3
    elif command -v pacman >/dev/null 2>&1; then "$@" pacman -S --needed --noconfirm -- python
    elif command -v dnf >/dev/null 2>&1; then "$@" dnf install -y --setopt=obsoletes=0 -- python3
    elif command -v yum >/dev/null 2>&1; then "$@" yum install -y --setopt=obsoletes=0 -- python3
    elif command -v zypper >/dev/null 2>&1; then "$@" zypper --non-interactive install --no-force-resolution -- python3
    elif command -v apk >/dev/null 2>&1; then "$@" apk add -- python3
    elif command -v pkg >/dev/null 2>&1; then "$@" pkg install -y -U -- python3
    else echo "saypipe: install Python 3 on the host first" >&2; exit 1; fi
fi
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    if sys.version_info < (3, 8):
        parser.error('Python 3.8 or newer is required')
    parser.add_argument('--remote')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--restore', action='store_true')
    parser.add_argument('--profile', action='append', default=[])
    parser.add_argument('--profiles-dir', type=Path, default=Path(__file__).resolve().parent / 'app-profiles')
    parser.add_argument('--ssh-arg', action='append', default=[])
    args = parser.parse_args()
    profiles = [] if args.restore else load_profiles(args.profiles_dir)
    names = {p['id'] for p in profiles}
    if not args.restore and set(args.profile) - names:
        parser.error('unknown profile: ' + ', '.join(sorted(set(args.profile) - names)))
    profiles = [p for p in profiles if p['id'] in args.profile] if args.profile else [p for p in profiles if p.get('default')]
    if not args.restore and not profiles:
        print('No app profiles selected')
        return 0
    if args.remote:
        if args.remote.startswith('-') or any(c.isspace() for c in args.remote):
            parser.error('invalid SSH host')
        code = 'BUNDLED_PROFILES = ' + repr(profiles) + '\n' + Path(__file__).read_text()
        # A base64 argument carries arbitrary profile/source bytes without shell evaluation.
        payload = base64.b64encode(code.encode()).decode()
        runner = 'import base64;exec(compile(base64.b64decode(' + repr(payload) + '),"<saypipe-apps>","exec"))'
        # Bundled execution has no file on the remote host. Supply a harmless virtual __file__.
        runner = '__file__="/saypipe-apps";' + runner
        script = (BOOTSTRAP if not args.check else 'set -eu\n')
        script += 'exec python3 -c ' + shlex.quote(runner) + (' --check' if args.check else '')
        script += ' --restore' if args.restore else ''
        selected = args.profile if args.restore else [p['id'] for p in profiles]
        script += ''.join(' --profile ' + shlex.quote(name) for name in selected) + '\n'
        return subprocess.run(['ssh'] + args.ssh_arg + ['-o', 'ConnectTimeout=10', args.remote, 'sh', '-s'], input=script, text=True).returncode
    if args.check:
        return 0 if all([apply_profile(p, True, plan) if plan else False
                         for p, plan in prepare_profiles(profiles, True)]) else 1
    state = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 'saypipe/apps'
    if args.restore and not state.exists():
        print('No managed app profiles')
        return 0
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = state / '.lock'
    if lock.is_symlink():
        raise ValueError('refusing setup lock symlink')
    with lock.open('a') as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        if args.restore:
            names = args.profile or sorted(p.stem for p in state.glob('*.json'))
            for name in names:
                restore_profile(state, name)
            return 0
        for profile, plan in prepare_profiles(profiles, False):
            if plan:
                apply_profile(profile, False, plan)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print('saypipe apps: ' + str(error), file=sys.stderr)
        sys.exit(1)
