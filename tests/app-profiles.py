#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Exercise real profile CLI entry points with private desktop and SSH fixtures."""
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
               'default': True, 'packages': {}, 'environment': {'APP_MODE': 'fast'},
               'direct_launch': True, 'default_mime_types': True}
    (profiles / 'example.json').write_text(json.dumps(profile))
    source = ('[Desktop Entry]\nType=Application\nName=Example\nExec=app-viewer %U\n'
              'DBusActivatable=true\nMimeType=image/png;image/jpeg;\n'
              '\n[Desktop Action Extra]\nExec=app-viewer --extra\n')
    (desktop_dir / 'example.desktop').write_text(source)
    defaults = base / 'defaults.json'
    defaults.write_text(json.dumps({'image/png': 'old.desktop', 'image/jpeg': 'old.desktop'}))
    def executable(name, text):
        p = tools / name
        p.write_text(text)
        p.chmod(0o700)
    executable('app-viewer', '#!/bin/sh\nexit 0\n')
    executable('update-desktop-database', '#!/bin/sh\nexit 0\n')
    executable('ssh', '#!/bin/sh\nexec /bin/sh\n')
    executable('xdg-mime', '#!' + sys.executable + '\n' + '''
import json,os,sys
from pathlib import Path
p=Path(os.environ['FIXTURE'])/'defaults.json'
d=json.loads(p.read_text())
a=sys.argv[1:]
if a[:2]==['query','default']:
 print(d.get(a[2],''))
elif a[0]=='default':
 if os.environ.get('FAIL_MIME')==a[2] and a[1]=='example.desktop':sys.exit(42)
 d[a[2]]=a[1];p.write_text(json.dumps(d))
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
    run()
    content = target.read_text()
    assert 'Exec=/usr/bin/env APP_MODE=fast ' + str(tools / 'app-viewer') + ' %U' in content
    assert 'DBusActivatable=false' in content
    assert '[Desktop Action Extra]\nExec=app-viewer --extra' in content
    assert set(json.loads(defaults.read_text()).values()) == {'example.desktop'}
    run('--check')
    state_file = base / 'state/saypipe/apps/example.json'
    state = json.loads(state_file.read_text())
    assert state['previous_defaults']['image/png'] == 'old.desktop'
    run()
    assert json.loads(state_file.read_text()) == state, 'rerun lost original backup'
    # A package update refreshes the override, while manual user edits are refused.
    (desktop_dir / 'example.desktop').write_text(source.replace('Name=Example', 'Name=Updated'))
    run()
    assert 'Name=Updated' in target.read_text()
    target.write_text(target.read_text() + '\n# user edit\n')
    run(success=False)
    assert '# user edit' in target.read_text()
    target.write_text(target.read_text().replace('\n# user edit\n', ''))
    # An intentional new image default survives refresh attempts.
    defaults.write_text(json.dumps({'image/png': 'user.desktop', 'image/jpeg': 'example.desktop'}))
    run(success=False)
    assert json.loads(defaults.read_text())['image/png'] == 'user.desktop'
    defaults.write_text(json.dumps({'image/png': 'example.desktop', 'image/jpeg': 'example.desktop'}))
    # SSH bundles carry custom profiles and honor explicit non-default selection.
    profile['default'] = False
    (profiles / 'example.json').write_text(json.dumps(profile))
    run('--remote', 'fixture', '--profile', 'example')
    run('--remote', 'fixture', '--profile', 'example', '--check')
    # Failed MIME changes restore the prior launcher and changed associations.
    target.unlink()
    state_file.unlink()
    defaults.write_text(json.dumps({'image/png': 'old.desktop', 'image/jpeg': 'old.desktop'}))
    profile['default'] = True
    (profiles / 'example.json').write_text(json.dumps(profile))
    run(success=False, extra_env={'FAIL_MIME': 'image/jpeg'})
    assert not target.exists()
    assert set(json.loads(defaults.read_text()).values()) == {'old.desktop'}
    run()
    # Public saypipe registration provisions the host, while offline/minimal
    # registration and ordinary launches retain their original transport behavior.
    executable('waypipe', '#!/bin/sh\necho "waypipe 0.11.3"\n')
    env['SAYPIPE_APP_PROFILES'] = str(profiles)
    for arguments in (['--host-add', 'fixture'], ['--setup-apps', 'fixture'],
                      ['--host-add', '--no-apps', 'minimal'], ['--host-add', '--force', 'offline']):
        r = subprocess.run([str(root / 'saypipe')] + arguments, env=env, capture_output=True, text=True)
        assert r.returncode == 0, (arguments, r.stdout, r.stderr)
    # Reject unknown instructions rather than accepting executable profile content.
    profile['command'] = 'touch /tmp/unsafe'
    (profiles / 'example.json').write_text(json.dumps(profile))
    run(success=False)
print('app profile checks passed')
