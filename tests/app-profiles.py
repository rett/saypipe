#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Exercise real profile CLI entry points with private desktop and SSH fixtures."""
import configparser
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parent.parent
helper = root / 'scripts/setup-apps.py'
with tempfile.TemporaryDirectory(prefix='saypipe-profiles-') as temporary:
    base = Path(temporary)
    tools = base / 'bin'
    tools.mkdir()
    profiles = base / 'profiles'
    profiles.mkdir()
    desktop_dir = base / 'vendor/applications'
    desktop_dir.mkdir(parents=True)
    env = os.environ.copy()
    env.update(HOME=str(base / 'home'), XDG_DATA_HOME=str(base / 'data'),
               XDG_CONFIG_HOME=str(base / 'config'), XDG_STATE_HOME=str(base / 'state'),
               XDG_DATA_DIRS=str(base / 'vendor'), PATH=str(tools) + ':' + os.environ['PATH'],
               FIXTURE=str(base))
    for name in ('home', 'config', 'data', 'state'):
        (base / name).mkdir()
    profile = {'schema': 1, 'id': 'example', 'desktop_id': 'example.desktop',
               'default': True, 'packages': {}, 'environment': {'GSK_RENDERER': 'cairo'},
               'direct_launch': True, 'default_mime_types': True}
    (profiles / 'example.json').write_text(json.dumps(profile))
    source = ('[Desktop Entry]\nType=Application\nName=Example\nExec=app-viewer %U\n'
              'DBusActivatable=true\nMimeType=image/png;image/jpeg;\n'
              '\n[Desktop Action Extra]\nExec=app-viewer --extra\n')
    (desktop_dir / 'example.desktop').write_text(source)
    defaults = base / 'config/mimeapps.list'
    def write_defaults(values):
        config = configparser.ConfigParser(interpolation=None)
        config.optionxform = str
        config['Default Applications'] = values
        config['Added Associations'] = {'image/png': 'associated.desktop;', 'image/jpeg': 'associated.desktop;'}
        with defaults.open('w') as out:
            config.write(out, space_around_delimiters=False)
    def read_defaults():
        config = configparser.ConfigParser(interpolation=None)
        config.optionxform = str
        config.read(defaults)
        return {key: value.rstrip(';') for key, value in config['Default Applications'].items()}
    write_defaults({'image/png': 'old.desktop', 'image/jpeg': 'old.desktop'})
    def executable(name, text):
        p = tools / name
        p.write_text(text)
        p.chmod(0o700)
    executable('app-viewer', '#!/bin/sh\nexit 0\n')
    executable('update-desktop-database', '#!/bin/sh\n[ "${FAIL_DATABASE:-0}" = 0 ] || exit 43\nexit 0\n')
    executable('ssh', '#!/bin/sh\nexec /bin/sh\n')
    executable('xdg-mime', '#!' + sys.executable + '\n' + '''
import configparser,os,sys
from pathlib import Path
p=Path(os.environ['XDG_CONFIG_HOME'])/'mimeapps.list'
c=configparser.ConfigParser(interpolation=None)
c.optionxform=str
c.read(p)
a=sys.argv[1:]
if a[:2]==['query','default']:
 print(c.get('Default Applications',a[2],fallback='').split(';')[0])
elif a[0]=='default':
 desktop,mime=a[1:]
 if not c.has_section('Added Associations'):c.add_section('Added Associations')
 old=c.get('Added Associations',mime,fallback='')
 values=[desktop]+[v for v in old.split(';') if v and v!=desktop]
 c.set('Added Associations',mime,';'.join(values)+';')
 failed=os.environ.get('FAIL_MIME')==mime and desktop=='example.desktop'
 if failed:
  c.set('Default Applications','text/plain','concurrent.desktop')
 else:c.set('Default Applications',mime,desktop+';')
 with p.open('w') as out:c.write(out,space_around_delimiters=False)
 if failed:sys.exit(42)
else:sys.exit(99)
''')
    def run(*args, success=True, extra_env=None):
        e = env.copy()
        e.update(extra_env or {})
        result = subprocess.run([sys.executable, str(helper), '--profiles-dir', str(profiles)] + list(args),
                                env=e, capture_output=True, text=True)
        assert (result.returncode == 0) == success, (args, result.returncode, result.stdout, result.stderr)
        return result
    target = base / 'data/applications/example.desktop'
    run('--check', success=False)
    assert not (base / 'state/saypipe').exists(), 'check mutated state'
    # A backend may follow a MIME symlink that atomic restoration cannot replace.
    saved_defaults = base / 'saved-mimeapps.list'
    defaults.rename(saved_defaults)
    defaults.symlink_to(saved_defaults)
    before_symlink = saved_defaults.read_bytes()
    run(success=False)
    assert defaults.is_symlink() and saved_defaults.read_bytes() == before_symlink
    assert not target.exists()
    defaults.unlink()
    saved_defaults.rename(defaults)
    # First-time setup backs up an existing regular launcher, including its mode.
    target.parent.mkdir(parents=True, exist_ok=True)
    original_launcher = b'[Desktop Entry]\nType=Application\nName=Custom\nExec=app-viewer --custom %U\n'
    target.write_bytes(original_launcher)
    target.chmod(0o600)
    run()
    first_record_path = base / 'state/saypipe/apps/example.json'
    first_record = json.loads(first_record_path.read_text())
    run('--restore', '--profile', 'example')
    # Reproduce interruption after the initial journal but before launcher replacement.
    first_record['pending_sha256'] = first_record.pop('sha256')
    first_record.pop('written_associations', None)
    first_record_path.write_text(json.dumps(first_record))
    run()
    run('--restore', '--profile', 'example')
    assert target.read_bytes() == original_launcher
    assert target.stat().st_mode & 0o777 == 0o600
    run('--restore', '--profile', 'example')  # Retried completed restore is a no-op.
    target.unlink()
    run()
    content = target.read_text()
    assert 'Exec=/usr/bin/env GSK_RENDERER=cairo ' + str(tools / 'app-viewer') + ' %U' in content
    assert 'DBusActivatable=false' in content
    assert '[Desktop Action Extra]\nExec=app-viewer --extra' in content
    assert set(read_defaults().values()) == {'example.desktop'}
    run('--check')
    state_file = base / 'state/saypipe/apps/example.json'
    state = json.loads(state_file.read_text())
    assert state['previous_defaults']['image/png'] == 'old.desktop'
    run()
    assert json.loads(state_file.read_text()) == state, 'rerun lost original backup'
    # A profile id remains bound to its recorded desktop launcher.
    changed_identity = dict(profile, desktop_id='different.desktop', default_mime_types=False)
    (desktop_dir / 'different.desktop').write_text(source)
    (profiles / 'example.json').write_text(json.dumps(changed_identity))
    run(success=False)
    assert not (base / 'data/applications/different.desktop').exists()
    (profiles / 'example.json').write_text(json.dumps(profile))
    # A refresh does not claim user edits in Added/Removed Associations.
    associations = configparser.ConfigParser(interpolation=None)
    associations.optionxform = str
    associations.read(defaults)
    associations['Added Associations']['image/png'] = 'example.desktop;user-extra.desktop;associated.desktop;'
    with defaults.open('w') as out:
        associations.write(out, space_around_delimiters=False)
    run()
    run('--restore', '--profile', 'example')
    associations.read(defaults)
    assert 'user-extra.desktop;' in associations['Added Associations']['image/png']
    run()
    # A package update refreshes the override, while manual user edits are refused.
    (desktop_dir / 'example.desktop').write_text(source.replace('Name=Example', 'Name=Updated'))
    run()
    assert 'Name=Updated' in target.read_text()
    target.write_text(target.read_text() + '\n# user edit\n')
    run(success=False)
    assert '# user edit' in target.read_text()
    target.write_text(target.read_text().replace('\n# user edit\n', ''))
    # Deletion of a completed managed override is also a user edit.
    managed_launcher = target.read_bytes()
    target.unlink()
    run(success=False)
    assert not target.exists()
    target.write_bytes(managed_launcher)
    # An intentional new image default survives refresh attempts.
    write_defaults({'image/png': 'user.desktop', 'image/jpeg': 'example.desktop'})
    run(success=False)
    assert read_defaults()['image/png'] == 'user.desktop'
    write_defaults({'image/png': 'example.desktop', 'image/jpeg': 'example.desktop'})
    # SSH bundles carry custom profiles and honor explicit non-default selection.
    profile['default'] = False
    (profiles / 'example.json').write_text(json.dumps(profile))
    before_selection = state_file.read_bytes()
    run('--remote', 'fixture')
    run('--remote', 'fixture', '--check')
    assert state_file.read_bytes() == before_selection
    run('--remote', 'fixture', '--profile', 'example')
    run('--remote', 'fixture', '--profile', 'example', '--check')
    # Failed MIME changes restore the prior launcher and changed associations.
    target.unlink()
    state_file.unlink()
    write_defaults({'image/png': 'old.desktop', 'image/jpeg': 'old.desktop'})
    profile['default'] = True
    (profiles / 'example.json').write_text(json.dumps(profile))
    run(success=False, extra_env={'FAIL_MIME': 'image/jpeg'})
    assert not target.exists()
    assert read_defaults()['image/png'] == 'old.desktop'
    assert read_defaults()['image/jpeg'] == 'old.desktop'
    assert read_defaults()['text/plain'] == 'concurrent.desktop'
    associations = configparser.ConfigParser(interpolation=None)
    associations.read(defaults)
    assert associations['Added Associations']['image/png'] == 'associated.desktop;'
    assert associations['Added Associations']['image/jpeg'] == 'associated.desktop;'
    assert not state_file.exists(), 'rolled-back first setup left an active owner record'
    run('--restore')
    run('--restore', '--profile', 'example')
    run()
    # Conflicting MIME ownership is detected before either desktop override changes.
    second = dict(profile, id='second', desktop_id='second.desktop')
    (profiles / 'second.json').write_text(json.dumps(second))
    (desktop_dir / 'second.desktop').write_text(source)
    before = target.read_bytes()
    run(success=False)
    assert target.read_bytes() == before
    assert not (base / 'data/applications/second.desktop').exists()
    second['default_mime_types'] = False
    second['environment'] = {'QT_QPA_PLATFORM': 'wayland'}
    (profiles / 'second.json').write_text(json.dumps(second))
    run()
    assert 'QT_QPA_PLATFORM=wayland' in (base / 'data/applications/second.desktop').read_text()
    run()
    run('--restore')
    assert not target.exists()
    assert read_defaults()['image/png'] == 'old.desktop'
    run()
    # Active ownership survives deselection or removal of a profile definition.
    second['default_mime_types'] = True
    (profiles / 'second.json').write_text(json.dumps(second))
    (profiles / 'example.json').unlink()
    before = target.read_bytes()
    run('--profile', 'second', success=False)
    assert target.read_bytes() == before
    (profiles / 'example.json').write_text(json.dumps(profile))
    second['default_mime_types'] = False
    (profiles / 'second.json').write_text(json.dumps(second))
    separate = base / 'separate-profiles'
    separate.mkdir()
    (separate / 'other.json').write_text(json.dumps(dict(profile, id='other', default_mime_types=False)))
    run('--profiles-dir', str(separate), success=False)
    assert target.read_bytes() == before
    # Public saypipe registration provisions the host, while offline/minimal
    # registration and ordinary launches retain their original transport behavior.
    executable('waypipe', '#!/bin/sh\necho "waypipe 0.11.3"\n')
    env['SAYPIPE_APP_PROFILES'] = str(profiles)
    for arguments in (['--host-add', 'fixture'], ['--setup-apps', 'fixture'],
                      ['--host-add', '--no-apps', 'minimal'], ['--host-add', '--force', 'offline']):
        r = subprocess.run([str(root / 'saypipe')] + arguments, env=env, capture_output=True, text=True)
        assert r.returncode == 0, (arguments, r.stdout, r.stderr)
    r = subprocess.run([str(root / 'saypipe'), '--restore-apps', 'fixture'], env=env, capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout, r.stderr)
    run()
    # Restoration can resume after the launcher is removed but cache refresh fails.
    run('--restore', '--profile', 'example', success=False, extra_env={'FAIL_DATABASE': '1'})
    assert not target.exists()
    assert json.loads(state_file.read_text())['restoring']
    run('--restore', '--profile', 'example')
    assert not state_file.exists()
    run()
    # Two concurrent setup operations serialize through the same kernel lock.
    commands = [sys.executable, str(helper), '--profiles-dir', str(profiles)]
    with (base / 'concurrent.log').open('w') as log:
        processes = [subprocess.Popen(commands, env=env, stdout=log, stderr=log) for _ in range(2)]
        assert all(p.wait(timeout=30) == 0 for p in processes)
    # Recover a crash after the backend changed one MIME type but before its
    # completion was journaled, then verify the recovered write can be undone.
    record = json.loads(state_file.read_text())
    desired_launcher = target.read_bytes()
    run('--restore', '--profile', 'example')
    pending = dict(record)
    pending.pop('sha256', None)
    pending.pop('written_associations', None)
    pending['pending_sha256'] = record['sha256']
    pending['pending_mime'] = 'image/png'
    pending['pending_before'] = {filename: {section: {'image/png': values.get('image/png')}
                                           for section, values in sections.items()}
                                  for filename, sections in record['previous_associations'].items()}
    pending['previous_desktop'] = None
    state_file.write_text(json.dumps(pending))
    target.write_bytes(desired_launcher)
    subprocess.run([str(tools / 'xdg-mime'), 'default', 'example.desktop', 'image/png'], env=env, check=True)
    # A failed retry must retain the original recovery record, not archive it
    # while the partially applied first attempt is still present.
    run(success=False, extra_env={'FAIL_MIME': 'image/jpeg'})
    assert state_file.exists()
    assert json.loads(state_file.read_text())['pending_sha256'] == pending['pending_sha256']
    run()
    run('--restore', '--profile', 'example')
    assert read_defaults()['image/png'] == 'old.desktop'
    # Restoration also reconciles a pending backend write without its profile file.
    state_file.write_text(json.dumps(pending))
    target.write_bytes(desired_launcher)
    subprocess.run([str(tools / 'xdg-mime'), 'default', 'example.desktop', 'image/png'], env=env, check=True)
    (profiles / 'example.json').unlink()
    run('--restore', '--profile', 'example')
    assert not target.exists()
    assert read_defaults()['image/png'] == 'old.desktop'
    assert not state_file.exists()
    # An interruption before the first launcher write is recoverable too.
    state_file.write_text(json.dumps(pending))
    run('--restore', '--profile', 'example')
    assert not state_file.exists()
    (profiles / 'example.json').write_text(json.dumps(profile))
    run()
    # Removed profile definitions can still restore their recorded settings.
    (profiles / 'example.json').unlink()
    run('--restore', '--profile', 'example')
    assert not target.exists()
    (profiles / 'example.json').write_text(json.dumps(profile))
    run()
    # Crash recovery accepts the recorded pending state and refuses a third-party default.
    record = json.loads(state_file.read_text())
    record['pending_sha256'] = record['sha256']
    state_file.write_text(json.dumps(record))
    run()
    assert 'pending_sha256' not in json.loads(state_file.read_text())
    for environment in ({'LD_PRELOAD': '/tmp/code.so'}, {'PATH': '/tmp'}):
        bad = dict(profile, environment=environment)
        (profiles / 'example.json').write_text(json.dumps(bad))
        run(success=False)
    for name in ('./payload.deb', 'dir/payload.deb', 'https://example.test/payload', '-y', 'openssh-server-', 'example+', 'example:amd64', 'example=1'):
        bad = dict(profile, packages={'apt-get': [name]})
        (profiles / 'example.json').write_text(json.dumps(bad))
        run(success=False)
    for desktop_id in ('../outside.desktop', 'bad\n.desktop', '[Other].desktop'):
        bad = dict(profile, desktop_id=desktop_id)
        (profiles / 'example.json').write_text(json.dumps(bad))
        run('--remote', 'fixture', success=False)
    (profiles / 'example.json').write_text(json.dumps(profile))
    original_source = (desktop_dir / 'example.desktop').read_text()
    (desktop_dir / 'example.desktop').write_text(source.replace('image/png;image/jpeg;', 'image/png;[Default Applications];'))
    run('--remote', 'fixture', success=False)
    (desktop_dir / 'example.desktop').write_text(original_source)
    # Cross-referenced prior desktop defaults on disjoint MIME types do not
    # create restoration dependencies between otherwise independent profiles.
    run('--restore')
    (desktop_dir / 'example.desktop').write_text(source.replace('image/png;image/jpeg;', 'image/png;'))
    (desktop_dir / 'second.desktop').write_text(source.replace('image/png;image/jpeg;', 'image/jpeg;'))
    second['default_mime_types'] = True
    (profiles / 'second.json').write_text(json.dumps(second))
    write_defaults({'image/png': 'second.desktop', 'image/jpeg': 'example.desktop'})
    run()
    run('--restore')
    assert read_defaults() == {'image/png': 'second.desktop', 'image/jpeg': 'example.desktop'}
    assert not target.exists()
    assert not (base / 'data/applications/second.desktop').exists()
    (desktop_dir / 'example.desktop').write_text(original_source)
    second['default_mime_types'] = False
    (profiles / 'second.json').write_text(json.dumps(second))
    write_defaults({'image/png': 'old.desktop', 'image/jpeg': 'old.desktop'})
    run()
    # Missing apps use only the declared package-manager argv and journal additions.
    executable('sudo', '#!/bin/sh\n[ "$1" = -n ] || exit 99\nshift\nexec "$@"\n')
    executable('dpkg-query', '#!' + sys.executable + '\n' + '''
import json,os,sys
from pathlib import Path
p=Path(os.environ['FIXTURE'])/'installed.json'
names=json.loads(p.read_text()) if p.exists() else []
if sys.argv[-1] not in names:sys.exit(1)
print('install ok installed',end='')
''')
    executable('apt-get', '#!' + sys.executable + '\n' + '''
import json,os,shutil,sys
from pathlib import Path
base=Path(os.environ['FIXTURE'])
assert sys.argv[1:5]==['install','-y','--no-remove','--'],sys.argv
installed=json.loads((base/'installed.json').read_text()) if (base/'installed.json').exists() else []
assert sys.argv[5:]==[name for name in ['example-app','xdg-utils'] if name not in installed],sys.argv
if os.environ.get('CONFLICTING_PKG')=='1':sys.exit(100)
(base/'installed.json').write_text(json.dumps(installed+sys.argv[5:]))
shutil.copyfile(base/'vendor/applications/example.desktop',base/'vendor/applications/packaged.desktop')
''')
    executable('pkg', '#!' + sys.executable + '\n' + '''
import json,os,shutil,sys
from pathlib import Path
base=Path(os.environ['FIXTURE'])
p=base/'installed.json'
if sys.argv[1:3]==['info','-e']:
 names=json.loads(p.read_text()) if p.exists() else []
 sys.exit(0 if sys.argv[-1] in names else 1)
assert sys.argv[1:5]==['install','-y','-U','--'],sys.argv
installed=json.loads((base/'installed.json').read_text()) if (base/'installed.json').exists() else []
assert sys.argv[5:]==[name for name in ['example-app','xdg-utils'] if name not in installed],sys.argv
if os.environ.get('CONFLICTING_PKG')=='1':sys.exit(100)
p.write_text(json.dumps(installed+sys.argv[5:]))
shutil.copyfile(base/'vendor/applications/example.desktop',base/'vendor/applications/packaged.desktop')
''')
    package_profile = dict(profile, id='packaged', desktop_id='packaged.desktop',
                           default_mime_types=False, packages={'apt-get': ['example-app', 'xdg-utils'],
                                                               'pkg': ['example-app', 'xdg-utils']})
    (base / 'installed.json').write_text(json.dumps(['xdg-utils']))
    (profiles / 'packaged.json').write_text(json.dumps(package_profile))
    (profiles / 'example.json').write_text(json.dumps(profile))
    run()
    events = [json.loads(line) for line in (base / 'state/saypipe/apps/package-events.jsonl').read_text().splitlines()]
    assert events[-1]['newly_installed'] == ['example-app']
    run()
    assert len((base / 'state/saypipe/apps/package-events.jsonl').read_text().splitlines()) == len(events)
    # A conflict requiring removal aborts before any preference changes.
    (desktop_dir / 'packaged.desktop').unlink()
    (base / 'installed.json').write_text('[]')
    before = target.read_bytes()
    run(success=False, extra_env={'CONFLICTING_PKG': '1'})
    assert target.read_bytes() == before
    (desktop_dir / 'packaged.desktop').write_text(source)
    unsupported = dict(profile, id='unsupported', desktop_id='unsupported.desktop', packages={})
    (profiles / 'unsupported.json').write_text(json.dumps(unsupported))
    assert 'SKIP unsupported' in run().stdout
    (profiles / 'unsupported.json').unlink()
    # Reject unknown instructions rather than accepting executable profile content.
    profile['command'] = 'touch /tmp/unsafe'
    (profiles / 'example.json').write_text(json.dumps(profile))
    run(success=False)
print('app profile checks passed')
