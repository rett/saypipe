.PHONY: bootstrap doctor test lint

# Development checks need no downloaded dependencies or application installation.
bootstrap: doctor
	@echo "Development tools are ready. See README.md to install saypipe."

doctor:
	@command -v git >/dev/null || { echo "missing: git"; exit 1; }
	@command -v bash >/dev/null || { echo "missing: bash 4.4 or newer"; exit 1; }
	@bash -c '(( BASH_VERSINFO[0] > 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] >= 4) ))' || { echo "missing: bash 4.4 or newer"; exit 1; }
	@command -v sh >/dev/null || { echo "missing: POSIX sh"; exit 1; }
	@command -v python3 >/dev/null || { echo "missing: python3"; exit 1; }
	@python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' || { echo "missing: Python 3.8 or newer"; exit 1; }
	@echo "ok: git, bash 4.4 or newer, POSIX sh, make"

test: doctor
	bash -n saypipe
	sh -n install.sh
	bash -n scripts/build-waypipe.sh
	bash -n completions/saypipe.bash
	bash tests/launch-session.sh
	bash tests/launch-errors.sh
	bash tests/config.sh
	bash tests/resolve.sh
	bash tests/probe.sh
	bash tests/diagnostics.sh
	bash tests/audio-forward.sh
	bash tests/install.sh
	python3 tests/app-profiles.py
	@if [ "$$(uname -s)" = Linux ]; then bash tests/build-helper.sh; else echo "skip: apt-only build helper checks"; fi
	@if command -v zsh >/dev/null; then zsh -n completions/_saypipe; else echo "skip: zsh completion syntax (zsh unavailable)"; fi
	@if command -v fish >/dev/null; then fish -n completions/saypipe.fish; else echo "skip: fish completion syntax (fish unavailable)"; fi

lint:
	shellcheck --severity=error saypipe install.sh scripts/build-waypipe.sh completions/saypipe.bash tests/*.sh
