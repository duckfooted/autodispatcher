# AutoDispatcher

AutoDispatcher is a tool to automatically render and edit NationStates dispatches from templates.
The application itself runs single passes without a timer, 
but comes with a systemd timer set to four hours by default.

## Requirements

- Linux host with systemd 240+ and Python 3.12+
- root access for installation and credential setup
- `rsync` (used by the install script)

## Installation

1. Copy this repository to the host.
2. Run the installer as root:

   ```bash
   sudo deploy/install.sh
   ```

   The installer creates a system user `autodispatcher`, installs the application to
   `/opt/autodispatcher`, bootstraps `/etc/autodispatcher/config.toml` and
   `/etc/autodispatcher/credentials.json` (existing files are not overwritten),
   prepares `/var/lib/autodispatcher`, and enables the `autodispatcher.timer` systemd timer.
   Use `sudo deploy/install.sh --no-start` to install without enabling it.

   If `/etc/autodispatcher/credentials.toml` file has no password and the session is not run
   with `--noninteractive`, the installer asks for a dispatch nation name and
   password (input hidden) and immediately exchanges them for an autologin token.
   Empty input or a piped stdin skips the prompt with a warning.
   `/etc/autodispatcher/credentials.toml`, which might contain a password, is shredded 
   immediately after the autologin setup.
   The example file in the deploy folder is the responsibility of the user.
   Don't leave passwords lying around unattended

3. Edit `/etc/autodispatcher/config.toml` if desired.
4. If you did not configure credentials yet, see the section below.

Re-running the installer upgrades the code without removing existing templates
or dispatch jobs.

## Configuration reference

All keys except `default_nation` and `default_region` are mandatory.

| Key | Example Default | Meaning |
| --- | --- | --- |
| `dispatch_directory` | `/var/lib/autodispatcher/dispatches` | Path to dispatch job TOML files |
| `template_directory` | `/var/lib/autodispatcher/templates` | Path to Jinja templates |
| `data_directory` | `/var/lib/autodispatcher/data` | Path to data directory, see below |
| `state_path` | `/var/lib/autodispatcher/state.json` | Path to JSON file containing persistent job state |
| `credentials_path` | `/run/credentials/autodispatcher.service/autodispatcher-creds` | Path to JSON containing credentials. Don't touch unless you're not using the systemd setup. |
| `api_url` | `https://www.nationstates.net/cgi-bin/api.cgi` | NS API URL. You probably don't want to change this. |
| `user_agent` | "Autodispatcher v0.1, by Democratic Wer" | NS API user agent, must be set. You should add yourself as the operator probably |
| `default_nation` | "the_west_pacific_master_dispatch" | Default dispatch nation |
| `default_region` | "the_west_pacific" | self-explanatory |

## Setting up credentials

AutoDispatcher can handle multiple dispatch nations with different passwords.
To add or change credentials for a dispatch nation, run `deploy/update_credentials.py`:
```bash
sudo python3 deploy/update_credentials.py set --file [credential file, probably /etc/autodispatcher/credentials.json]
```

To remove credentials, use the same script:
```bash
sudo python3 deploy/update_credentials.py remove [name] --file [credential file, probably /etc/autodispatcher/credentials.json]
```

Both of these actions require sudo rights.
In general, the credentials file should only be accessible to root.

## Shared credential setup

The `update_credentials.py` flow above means the operator handles every nation
password. 
To have users set up their own credentials, use this split setup instead:

1. **`/opt/autodispatcher/bin/cred-exchange`** -- runs as the *unprivileged*
   user. It prompts for nation and password, exchanges the password for an
   autologin token, and hands the token to the shim via sudo. 
   The password never enters root code, logs, or argv.
2. **`/usr/local/sbin/dispatch-cred-shim`** -- the only thing sudo runs.
   Root-owned, stdlib-only, takes no arguments.
   It reads nation and token from stdin,
   re-verifies the token against the NationStates API, and merges it into
   `/etc/autodispatcher/credentials.json` under a lock, atomically, mode
   0600. It refuses to overwrite a corrupt credentials file.

### Setup

**One shared account**: for pseudonymous contributors who have
no other account on the host. 

1. Create the shared account and put it in the dispatch group:

   ```bash
   sudo useradd -m -s /bin/bash dispatch-creds
   sudo groupadd dispatch
   sudo usermod -aG dispatch dispatch-creds
   ```

2. Install a sudoers rule like in `deploy/shared_credentials/dispatch-cred-sudoers.example`:

   ```bash
   sudo visudo -f /etc/sudoers.d/dispatch-cred-shim
   ```

3. Restrict SSH for that account in `/etc/ssh/sshd_config`:

   ```
   Match User dispatch-creds
       ForceCommand /opt/autodispatcher/bin/cred-exchange
       AllowTcpForwarding no
       X11Forwarding no
       PermitTunnel no
       PermitUserEnvironment no
   ```

   then `sudo systemctl reload sshd`.

4. Put each person's SSH key on its own line in
   `/home/dispatch-creds/.ssh/authorized_keys`.

   The shim logs `SUDO_USER`, which is always `dispatch-creds`;
   per-person trail comes only from `sshd` authentication log.
   Requires review of `authorized_keys` whenever revoking someone,
   anyone with access can edit that.

**Per-person accounts**: for existing users or stricter audit needs.

1. Put each maintainer in the dispatch group:

   ```bash
   sudo groupadd dispatch
   sudo usermod -aG dispatch alice
   sudo usermod -aG dispatch bob
   ```

2. Install the same sudoers rule (`deploy/shared_credentials/dispatch-cred-sudoers.example`).

   A `Match Group dispatch` block with the `ForceCommand`/forwarding restrictions
   as above can be done, but applies to *every* SSH login of every member,
   including their normal shell access. Likely inadvisable.

`sshd` logs which account logged in, and the shim logs the correct `SUDO_USER`.
Requires no additional revocation audit after `gpasswd -d`.

### Usage

Users run `ssh dispatch-creds@host` (with `ForceCommand` in place)
or log in and run `/opt/autodispatcher/bin/cred-exchange` (without), 
and enter credentials. With `ForceCommand`, they will be logged out immediately after. 
Over SSH use `ssh -t` so the password prompt can hide the input; without a pty,
`getpass` falls back to visible reading. 
Removing a nation's credentials stays an operator action (`update_credentials.py remove`),
as does changing SSH keys or group membership.

**Important note**: The operator controls the machine. They could see your
autologin tokens if they wish, and if malicious, could capture passwords
during submission. (Just like any other login page.)
No password is ever stored on disk, logged or visible.

Users *cannot* scramble or remove their own credentials under this setup. 
Removal is strictly under operator control. If you think the operator is
malicious, rotate relevant nation passwords immediately; this invalidates autologin
tokens.

## Writing jobs

Each `*.toml` file in `/var/lib/autodispatcher/dispatches` is one dispatch job:

```toml
template = "template_name.tmpl"   # required, relative to /var/lib/autodispatcher/templates

id = 1234                         # optional: dispatches without ID are created first (barely tested, do at own risk)
title = "Dispatch title"          # required
category = "bulletin"
subcategory = "news"              # optional: default is bulletin -> news

nation = "testlandia"             # optional if default_nation is defined
region = "testregionia"           # optional if default_region is defined or the job does not require data

requires = "nations"              # optional: see below

push_mode = "on_change"           # optional: "always" | "on_change" (default)
compare_initial_text = true       # optional: if pushed on change, check against live dispatch text before first push
interval = "24h"                  # optional; see "Push intervals" below
```

Templates are Jinja2 files under `/var/lib/autodispatcher/templates`. Undefined
variables abort the render of that job instead of producing an empty
payload.

A job with the default `push_mode = "on_change"` is only pushed when its text
changed since the last successful push.

Setting `requires = "nations"` makes the dispatcher pull nation data for the specified 
region (or default region) from the NS API, unless an earlier job has pulled this data already.
This allows the variables `[region].nations.[total | new | gone]` to be used in the template.
Every template can only require data from one region.

(Technically, this is not quite true -- every job can use data generated by earlier jobs.
Since they're run in arbitrary order, this behaviour cannot be relied upon, though. And also should not, 
because I believe this to be a very reasonable restriction. Just don't.)

### Push intervals

`interval = "<N><unit>"` (units `h`, `d`, e.g. `"24h"`, `"7d"`) limits a `push_mode = "always"` job to one push per interval:

- a job that was never pushed is due immediately;
- after a successful push, further passes skip it (`not due`) until the
  interval has elapsed, then push on the first pass afterwards;
- a failed push does not count, so the job stays due and is retried on the
  next pass;
- the effective granularity is the timer cadence: a due time is served by
  the first pass at or after it expires, so `"24h"` with four-hour passes
  can be served up to four hours late.
- if lateness due to jitter is unacceptable, specify a smaller interval
  than timer cadence.

The interval has no effect on `push_mode = "on_change"` jobs: changes still push
on the next pass, unchanged jobs are still skipped. A daily update is
therefore `push_mode = "always"` with `interval = "24h"`.

### Template variables

Variables are loaded from the data directory. This directory contains a `data.toml` file, which should contain
static variables known in advance.
In the future, if we get an unmaintainably large number of variables in there, I may consider splitting this into
multiple files. For now, it'll probably be fine.

The directory also contains a `generated` folder, don't touch it.

## Uninstallation

To uninstall while keeping credentials and data:

```bash
sudo deploy/uninstall.sh
```

Add `--purge` to also delete `/etc/autodispatcher` and `/var/lib/autodispatcher` (destroying
credentials and push history) and remove the `autodispatcher` user. Credential files are
shredded via the `shred` utility.
