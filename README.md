# AutoDispatcher

AutoDispatcher is a tool to automatically render and edit NationStates dispatches from templates.
The application itself runs single passes without a timer, 
but comes with a systemd timer set to four hours by default.

## Requirements

- Linux host with systemd 240+ and Python 3.12+
- root access for installation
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

## Writing jobs

Each `*.toml` file in `/var/lib/autodispatcher/jobs` is one dispatch job:

```toml
template = "template_name.tmpl"   # required, relative to /var/lib/autodispatcher/templates

id = 01234                        # optional: dispatches without ID are created first (barely tested, do at own risk)
title = "Dispatch title"          # technically optional, should probably be required really...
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

A job with the default `push = "on_change"` is only pushed when its text
changed since the last successful push.

Setting `requires = "nations"` makes the dispatcher pull nation data for the specified 
region (or default region) from the NS API, unless an earlier job has pulled this data already.
This allows the variables `[region].nations.[total | new | gone]` to be used in the template.
Every template can only require data from one region.

(Technically, this is not quite true -- every job can use data generated by earlier jobs.
Since they're run in arbitrary order, this behaviour cannot be relied upon, though. And also should not, 
because I believe this to be a very reasonable restriction. Just don't.)

### Push intervals

`interval = "<N><unit>"` (units `h`, `d`, e.g. `"24h"`, `"7d"`) limits a `push = "always"` job to one push per interval:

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

The interval has no effect on `push = "on_change"` jobs: changes still push
on the next pass, unchanged jobs are still skipped. A daily update is
therefore `push = "always"` with `interval = "24h"`.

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
credentials and push history) and remove the `autodispatcher` user.

