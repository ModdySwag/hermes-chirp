# Security

chirp is a local Hermes plugin. It plays sound files and keeps its settings in a JSON file on your
machine. It has no server, no account and no telemetry.

## What leaves your machine

Only two things, and only when you ask for them:

- **The pack index and pack zips**, fetched when you open the sound-set library or install a pack from
  the panel or Studio. The default index is this repository's `packs-v1` release; your own `file://` or
  `http(s)://` index works too.
- **Nothing else.** No usage data, no crash reports, no update check.

The Studio (`hermes chirp studio`) binds `127.0.0.1` only and refuses any request without the token
generated for that process. It is not reachable from your network.

## Sound never breaks a turn

Every cue is fired on a worker thread and wrapped: a missing file, a broken WAV, a closed audio
device or a refused permission aborts the cue, not the turn. `HERMES_CHIRP=0` disables the plugin
without touching its settings.

## Reporting a problem

Email `admin@moddys.net` with the version from `plugin.yaml`, what you did,
and what happened. For anything that looks like a vulnerability, please mail it rather than opening a
public issue, and give me a chance to ship a fix first.

`hermes chirp diagnostics --zip` builds a redacted bundle (doctor output, settings with secrets
stripped, and the tail of the event, alert, panel and tray logs) if you want to attach one.

## Supported versions

The latest release on the `master` branch. Fixes go into a new version; there are no backports.
