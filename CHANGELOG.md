# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.2] - 2026-12-21

### Fixed

- Report a launch that fails while preparing its connection right away, instead of waiting a minute and claiming success.
- Give apps left over from a lost connection their full 3 seconds to exit on hosts whose `sh` is dash.
- Keep an app running when only its local saypipe worker was killed and its connection still works.
- Stop a finishing launch from occasionally deleting its own output before the failure is logged or reported.
- Say in foreground mode when a dead shared connection is being replaced, and explain a missing D-Bus session helper in `--probe`.

## [0.1.1] - 2026-12-21

### Fixed

- Launch again after a dropped connection: replace a shared connection that stopped responding once the host is reachable, report an unreachable host instead of claiming success, and stop apps that the lost connection left running on the host, which could swallow the next launch.
- Find the desktop portal in `--probe` where distributions install it, outside `PATH`.

## [0.1.0] - 2026-11-13

### Fixed

- Fall back to portable path resolution when readlink cannot canonicalize a new configuration file, preserve cyclic symlinks instead of replacing them, and use FreeBSD’s base tcsh in CI.

- Preserve unexpected startup and delayed launch failures in bounded private logs, and clean up workers and forwarded audio sockets on interruption.
- Serialize atomic configuration updates, preserve symlink targets and permissions, and report write failures accurately.
- Require exact entries for removals and prefer exact user-qualified default commands.
- Validate framed remote waypipe version checks, propagate probe application failures, bound post-authentication probes, and detect libpulse from any available candidate.
- Preserve command text across fish and csh login shells, including multiline commands and backslashes.
- Validate installer Bash/SSH requirements, stage copied files, report completion failures, and confine custom-prefix completions.
- Refuse unsafe source-build prefixes and unfamiliar or dirty checkouts, and stage private FFmpeg replacement with rollback.
- Start remote commands on a private D-Bus session when available, so portal file dialogs inherit the launch’s waypipe display.

### Added

- Foreground/verbose launch modes, local doctor diagnostics and an installed version command.
- Isolated concurrency, error, probe, audio-forwarding, diagnostics, installer and build-helper tests, plus Bash 4.4, Alpine and FreeBSD CI jobs.

- Development setup checks, shell syntax CI and contributor instructions for the qargi gitflow workflow.
