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
            if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9+_.:/-]*', name):
                raise ValueError('invalid package name')
    environment = profile.get('environment', {})
    if not isinstance(environment, dict):
        raise ValueError('environment must be an object')
    for key, value in environment.items():
        if not re.fullmatch(r'[A-Z_][A-Z0-9_]*', key) or not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:/+-]*', value):
            raise ValueError('invalid environment assignment')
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


def install_packages(manager, names):
    switches = {'apt-get': ['install', '-y'], 'dnf': ['install', '-y'],
                'yum': ['install', '-y'], 'pacman': ['-S', '--needed', '--noconfirm'],
                'zypper': ['--non-interactive', 'install'], 'apk': ['add'], 'pkg': ['install', '-y']}
    prefix = []
    if os.geteuid() != 0:
        if shutil.which('sudo'):
            prefix = ['sudo', '-n']
        elif shutil.which('doas'):
            prefix = ['doas', '-n']
        else:
            raise ValueError('install packages as administrator first: ' + ' '.join(names))
    command(prefix + [manager] + switches[manager] + names)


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


def restore_default(mime, old, desktop_id):
    if mime_default(mime) != desktop_id:
        return
    if old:
        command(['xdg-mime', 'default', old, mime])
        return
    # Removing just this desktop id preserves unrelated changes and associations.
    config = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config')))
    data = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share')))
    for directory in (config, data / 'applications'):
        for path in directory.glob('*mimeapps.list'):
            before = path.read_text()
            active = False
            lines = []
            for line in before.splitlines():
                if line.startswith('['):
                    active = line == '[Default Applications]'
                if active and line.startswith(mime + '='):
                    values = [v for v in line.split('=', 1)[1].split(';') if v and v != desktop_id]
                    if not values:
                        continue
                    line = mime + '=' + ';'.join(values) + ';'
                lines.append(line)
            after = '\n'.join(lines) + '\n'
            if after != before:
                atomic_write(path, after.encode(), path.stat().st_mode & 0o777)


def apply_profile(profile, check):
    manager = package_manager()
    source = desktop_source(profile['desktop_id'])
    if not source or not shutil.which('xdg-mime'):
        packages = profile.get('packages', {}).get(manager)
        if not packages:
            print('SKIP {}: no package mapping for {}'.format(profile['id'], manager or 'this platform'))
            return True
        if check:
            print('MISSING ' + profile['id'])
            return False
        install_packages(manager, packages)
        source = desktop_source(profile['desktop_id'])
        if not source:
            raise ValueError('package did not provide ' + profile['desktop_id'])
    if not shutil.which('xdg-mime'):
        raise ValueError('xdg-mime is required (install xdg-utils)')
    desired, mimes = render_desktop(source.read_text(), profile)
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
    if previous is not None and previous != desired:
        accepted = {record.get('sha256'), record.get('pending_sha256')} if record else set()
        if digest(previous) not in accepted:
            raise ValueError('custom desktop override preserved: ' + str(target))
    if record and record.get('sha256') and not record.get('pending_sha256'):
        for mime in record.get('managed_mime_types', []):
            if mime in current_defaults and current_defaults[mime] != profile['desktop_id']:
                raise ValueError('custom MIME default preserved: ' + mime)
    if record is None:
        record = {'desktop_id': profile['desktop_id'], 'previous_defaults': current_defaults,
                  'previous_desktop': base64.b64encode(previous).decode() if previous is not None else None}
    for mime, old in current_defaults.items():
        record['previous_defaults'].setdefault(mime, old)
    record['managed_mime_types'] = mimes
    rollback_record = json.loads(json.dumps(record))
    record['pending_sha256'] = digest(desired)
    # Record the original associations before mutation; retained across retries/upgrades.
    atomic_write(record_path, (json.dumps(record, indent=2) + '\n').encode())
    try:
        atomic_write(target, desired, previous_mode)
        for mime, old in current_defaults.items():
            if old != profile['desktop_id']:
                command(['xdg-mime', 'default', profile['desktop_id'], mime])
        if any(mime_default(m) != profile['desktop_id'] for m in mimes):
            raise ValueError('image default verification failed')
        if shutil.which('update-desktop-database'):
            command(['update-desktop-database', str(target.parent)])
    except Exception:
        if previous is None:
            target.unlink(missing_ok=True)
        else:
            atomic_write(target, previous, previous_mode)
        for mime, old in current_defaults.items():
            if old != profile['desktop_id']:
                restore_default(mime, old, profile['desktop_id'])
        atomic_write(record_path, (json.dumps(rollback_record, indent=2) + '\n').encode())
        raise
    record['sha256'] = digest(desired)
    record.pop('pending_sha256', None)
    atomic_write(record_path, (json.dumps(record, indent=2) + '\n').encode())
    print('READY ' + profile['id'])
    return True


BOOTSTRAP = '''set -eu
if ! command -v python3 >/dev/null 2>&1; then
    if [ "$(id -u)" = 0 ]; then set --; else
        if command -v sudo >/dev/null 2>&1; then set -- sudo -n
        elif command -v doas >/dev/null 2>&1; then set -- doas -n
        else echo "saypipe: install Python 3 on the host first" >&2; exit 1; fi
    fi
    if command -v apt-get >/dev/null 2>&1; then "$@" apt-get install -y python3
    elif command -v pacman >/dev/null 2>&1; then "$@" pacman -S --needed --noconfirm python
    elif command -v dnf >/dev/null 2>&1; then "$@" dnf install -y python3
    elif command -v yum >/dev/null 2>&1; then "$@" yum install -y python3
    elif command -v zypper >/dev/null 2>&1; then "$@" zypper --non-interactive install python3
    elif command -v apk >/dev/null 2>&1; then "$@" apk add python3
    elif command -v pkg >/dev/null 2>&1; then "$@" pkg install -y python3
    else echo "saypipe: install Python 3 on the host first" >&2; exit 1; fi
fi
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    if sys.version_info < (3, 8):
        parser.error('Python 3.8 or newer is required')
    parser.add_argument('--remote')
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--profile', action='append', default=[])
    parser.add_argument('--profiles-dir', type=Path, default=Path(__file__).resolve().parent / 'app-profiles')
    parser.add_argument('--ssh-arg', action='append', default=[])
    args = parser.parse_args()
    profiles = load_profiles(args.profiles_dir)
    names = {p['id'] for p in profiles}
    if set(args.profile) - names:
        parser.error('unknown profile: ' + ', '.join(sorted(set(args.profile) - names)))
    profiles = [p for p in profiles if p['id'] in args.profile] if args.profile else [p for p in profiles if p.get('default')]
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
        script += ''.join(' --profile ' + shlex.quote(p['id']) for p in profiles) + '\n'
        return subprocess.run(['ssh'] + args.ssh_arg + ['-o', 'ConnectTimeout=10', args.remote, 'sh', '-s'], input=script, text=True).returncode
    if args.check:
        return 0 if all([apply_profile(p, True) for p in profiles]) else 1
    state = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 'saypipe/apps'
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = state / '.lock'
    if lock.is_symlink():
        raise ValueError('refusing setup lock symlink')
    with lock.open('a') as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        for profile in profiles:
            apply_profile(profile, False)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print('saypipe apps: ' + str(error), file=sys.stderr)
        sys.exit(1)
