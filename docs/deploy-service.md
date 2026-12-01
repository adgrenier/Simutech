# Deploying the Simutech PI push on a script server

Every 10 minutes a scheduled task condenses the new 50 Hz Raw files of the four Loggers
(Hub, Nacelle, Tower_Top, Tower_Bot) into 1 s Summaries and writes them to PI
(`serveur-pi`): the mean into the existing `…Simutech.<channel>` tags, and ac_rms, std and band
RMS into `<tag>.ac_rms`, `<tag>.std`, `<tag>.band_<name>_rms`. In AF they appear under
`TechnoCentre\AF to Serveur-PI MDB\SNEEC\WEC001\CALC\Simutech\<Logger>\Simutech_1HZ`, the
statistics as child attributes of each channel. Tags, AF attributes and code details:
`src/simutech/pi_push.py` and the README.

## What to expect (measured 2026-11-30)

| Item | Value |
|---|---|
| Run interval | 10 min (first start 00:02, then :12, :22 …) |
| Lag of PI behind real time | 5 to 17 min (5 min Raw files + 60 s settle + up to 10 min wait) |
| One run | under 1 min: listing about 5 s per Logger, a few new files to condense, about 44 000 values to write |
| PI write speed | about 8 000 values/s (6.3 M values per day in total) |
| Catch-up after downtime | automatic, from the checkpoint; about 13 min of writing per day missed |
| Disk (`output\`) | about 75 MB per day of Summary files, about 27 GB per year; logs a few MB per month |

Summary files are kept: they are the only copy of min, max, n_valid, n_clipped and stuck,
which are not written to PI.

## 1. Prerequisites (ask IT)

- [ ] Windows Server with Windows PowerShell 5.1 and .NET Framework 4.8.
- [ ] **PI AF Client** (provides the AF SDK) installed, with `serveur-pi` in its known PI
      servers (PI System Explorer > Connections shows it).
- [ ] A **service account**, e.g. `EOLIEN\svc-simutech`, with:
  - "Log on as a batch job" on the server;
  - read access to the Logger data `0373-03\Logger_Data`: NTFS read on its local folder if
    the script server hosts the `Donnees_Script_Projet` share, else read on
    `\\192.168.80.28\Donnees_Script_Projet\0373-03\Logger_Data`;
  - a PI mapping to an identity that can read and write the Simutech tags. Today the tags
    give `PIWorld: A(r,w)`, so any account can write them; a dedicated identity
    (e.g. "Simutech Writers") with write access, and PIWorld read only, is safer.
- [ ] Network from the server: TCP 5450 to `serveur-pi` (PI Data Archive), SMB 445 to
      192.168.80.28, and HTTPS to python.org and pypi.org (or use the offline option below).
- [ ] `git` on the server, or copy the repository folder there.

Python does not need to be installed beforehand: the installer puts a private copy in
`C:\Nergica\Simutech\python313` if it is missing (see Containment).

## 2. Install

In an **elevated** Windows PowerShell on the server:

```powershell
git clone https://github.com/adgrenier/Simutech.git C:\Nergica\Simutech\repo
cd C:\Nergica\Simutech\repo\deploy
.\install.ps1 -ServiceAccount EOLIEN\svc-simutech
```

It then:

1. locks `C:\Nergica\Simutech` down: Administrators and SYSTEM full control, the service
   account read everywhere and modify only in `output\` and `logs\`, nothing inherited from
   `C:\` (where ordinary users can create and change files), so nobody else can alter the
   code the task runs;
2. puts a private Python 3.13 in `C:\Nergica\Simutech\python313` if missing: a **copy** of a
   python.org Python 3.13 already on the server (without its site-packages), else a fresh
   install of 3.13.14 there. Either way `python.exe` (or the installer) must be signed by the
   Python Software Foundation. The python.org installer cannot add a second 3.13 next to an
   existing one, hence the copy;
3. creates `C:\Nergica\Simutech\venv` if missing and installs the versions pinned in
   `deploy\requirements.lock`, then this package;
4. writes `C:\Nergica\Simutech\config.json` if it does not exist yet (section 3) and prints
   the four Logger folders it uses; it stops if one of them is not found;
5. checks that the AF SDK loads and `serveur-pi` answers;
6. asks for the service account's password and registers the task **"Simutech PI push"**,
   **disabled**, so it never runs next to another copy before cutover.

Options: `-Root E:\Simutech` (another folder), `-DataRoot <folder holding 0373-03\Logger_Data>`
(Logger data elsewhere), `-EveryMinutes 5`, `-Enable` (register enabled),
`-PythonSource <python.exe of an installed Python 3.13>` (copy that one),
`-PythonInstaller <path to python-3.13.14-amd64.exe>` (no download), `-Wheelhouse <folder>`
(no internet, see below).

The repository must be in its own folder (`C:\Nergica\Simutech\repo`), not in
`C:\Nergica\Simutech` itself; the installer refuses that.

### Without internet on the server

On a PC with internet and Python 3.13, from the repository folder:

```powershell
py -3.13 -m pip download -r deploy\requirements.lock setuptools -d wheelhouse --only-binary=:all: --platform win_amd64 --python-version 3.13
```

Copy `wheelhouse\` and `python-3.13.14-amd64.exe` (from python.org) to the server, then:

```powershell
.\install.ps1 -ServiceAccount EOLIEN\svc-simutech -Wheelhouse C:\Nergica\wheelhouse -PythonInstaller C:\Nergica\python-3.13.14-amd64.exe
```

## 3. Server `config.json`

The installer writes `C:\Nergica\Simutech\config.json` from the repository's `config.json`
(`deploy\server_config.py`), changing only:

| Key | Server value | Why |
|---|---|---|
| each Logger's `folder` | `<data root>/0373-03/Logger_Data/<Hub, Nacelle, Tower_Top or Tower_Bottom>` | the service account has no `M:` drive |
| `output_folder` | `C:/Nergica/Simutech/output` | local disk, not OneDrive or the share |
| `listing_cache_hours` | `0` | list the folders every run (about 5 s each over the network, less locally); with 24 new files stay invisible for a day |
| `settle_seconds` | `60` | a Raw file written in the last minute waits for the next run |
| `report_days` | `30` | the quality report reads only the last 30 days, so runs do not slow down over time |

The data root (the folder that `M:` maps) is, in order: `-DataRoot` if given; the **local
path** of the `Donnees_Script_Projet` share if the script server hosts it (local disk, no
network); else the share itself, `\\192.168.80.28\Donnees_Script_Projet`.

The file is never overwritten afterwards, so later edits stay. To regenerate it (e.g. after a
config change in the repository), delete it and run `install.ps1` again. `pi_server`,
`pi_start_days`, `af_root` and the `pi_tags` are copied unchanged.

**Start and forward-only rule.** A Logger with no PI checkpoint yet (`output\<Logger>\pi_checkpoint.json`)
starts at midnight UTC `pi_start_days` (3) days before its first run. From then on each run goes
on from the checkpoint only, catching up any downtime; nothing earlier is ever sent.

## 4. Cutover from the development PC

1. Make sure nothing runs on the PC any more (no `simutech.pi_push` in progress).
2. Copy each Logger folder of the PC's `output\summaries\` (Hub, Nacelle, Tower_Top,
   Tower_Bot) to `C:\Nergica\Simutech\output\`. They hold the condense checkpoint, the PI checkpoint
   (`pi_checkpoint.json`, last second sent) and the band filter state, so the server goes on
   where the PC stopped: no gap, no filter restart. `listing.json` may be left out.
3. Start the task and watch the first run:

   ```powershell
   Enable-ScheduledTask "Simutech PI push"
   Start-ScheduledTask "Simutech PI push"
   Get-Content C:\Nergica\Simutech\logs\simutech_$(Get-Date -Format yyyy-MM).log -Tail 30 -Wait
   ```

   A good run ends with one line per Logger, `N values written, last second …`, then
   `==== … end, exit 0`. The first run also catches up the time since the PC's last run.

Without the PC's folders the server simply starts fresh: each Logger begins at midnight UTC
three days back (`pi_start_days`), re-writing identical values where the PC already did, and band
RMS settles during the first `band_window_seconds` (10 s). That first run is longer (about
15–20 min per day of data); if it reaches the task's 1-hour limit, the next run carries on.

## 5. Checking it works

- Task Scheduler > "Simutech PI push": **Last Run Result 0x0**, next run within 10 minutes.
- PI System Explorer > `…\Simutech\Hub\Simutech_1HZ` > `Rot_Az_X` and its `ac_rms`, `std`,
  `band_A_rms`: values up to about 15 minutes ago.
- `C:\Nergica\Simutech\output\<Logger>\<Logger>_report.html`: data health of the last 30 days.

## 6. Monitoring

- **Task result**: 0x1 means a Raw file could not be read or PI rejected values; the monthly
  log has the details. The run goes on with the other files; PI errors stop that run.
- **Data freshness in AF (recommended)**: add an analysis like the existing `Age`/`Health`
  ones on each `Simutech_1HZ`, for example minutes since the last value of
  `Tow_bot_Bend_00`, and flag it above 30 min. It catches a stopped task, server, share or
  Logger.
- Expected gaps, not faults: Hub `B1_Root_Flap` and `B3_Root_Flap` (sensors always empty),
  `B1/B2/B3_Mid_Flap` mostly empty; any second without valid samples has no PI value.

## 7. Upgrade, rollback, uninstall

- **Upgrade**: `git pull` in `C:\Nergica\Simutech\repo`, then `.\install.ps1 -ServiceAccount …`
  again (keeps the task's enabled state only if you pass `-Enable`; otherwise re-enable it).
  `config.json`, `output\`, `logs\` are kept.
- **Rollback**: `git checkout <previous tag or commit>`, run `install.ps1` again.
- **Uninstall**: `Unregister-ScheduledTask "Simutech PI push"` and delete `C:\Nergica\Simutech`.
  Only if the installer installed Python (rather than copying an existing one), also remove
  "Python 3.13.14 (64-bit)" in Apps, provided nothing else uses it.

## Containment (other Pythons, Anaconda)

The install touches nothing outside `C:\Nergica\Simutech` except the scheduled task (and, only
when Python had to be installed rather than copied, its entry in Apps):

- Python goes to `C:\Nergica\Simutech\python313` with no PATH change, no `py` launcher and no `.py`
  file association; `python`, `py` and `conda` on the server resolve exactly as before. When an
  existing Python 3.13 is copied, the original is only read, never changed.
- Packages are installed only into `C:\Nergica\Simutech\venv`; `PIP_REQUIRE_VIRTUALENV=1` makes pip
  refuse any other target, and user site-packages are disabled.
- `install.ps1` and `run.ps1` clear `PYTHONPATH`, `PYTHONHOME`, `PYTHONSTARTUP` and pip user
  settings for their own process, so an Anaconda (or other) environment set on the account
  cannot leak in, and nothing is written back to it.
- The AF SDK is loaded from the PI client install; nothing is registered in the GAC.

Do not create the venv from an Anaconda Python or `conda activate` before running the
scripts: the private Python is what keeps the two apart.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Install stops with "The repository is in C:\Nergica\Simutech itself" | clone it to `C:\Nergica\Simutech\repo` instead (delete the misplaced copy first) |
| Install stops with "The Python installer put nothing in …" | a Python 3.13 is installed but not registered; pass its `python.exe` with `-PythonSource` |
| Install stops with "Logger folders not found" | wrong data root: pass `-DataRoot <folder holding 0373-03\Logger_Data>` |
| `FileNotFoundError` / access denied on a Logger folder | the service account lacks read on the Logger data (NTFS locally, or the share) |
| `PI server 'serveur-pi' is not known on this machine` | PI AF Client not installed, or `serveur-pi` missing from its known servers |
| `PI rejected N of M values` | the service account's PI identity cannot write the tags |
| `pi_tags names unknown Channel` | a `pi_tags` entry does not match a Channel name in the config |
| No new values, exit 0 | `listing_cache_hours` not 0, or the Loggers stopped writing (check `Simutech_*_LastScan` / `Status` in AF) |
| Task never starts | task disabled, wrong password, or "Log on as a batch job" missing |

## Open items (not done by the installer)

- The 26 mean tags still hold the March 2026 test load (3 693 279 values before
  2026-11-30 00:00 UTC). Deleting them needs a separate, explicit decision.
- Tighten tag security (PIWorld currently has write).
- Tag `SNEEC.WEC001/WNAC.CR6.1.Simutech_Nacelle` (AF `simutechDownSample`) is not written; its
  purpose is unknown.
- New bands or channels need their tags and AF attributes created first, by an account that
  may create PI points and edit the AF database:
  `C:\Nergica\Simutech\venv\Scripts\simutech-pi-push.exe --config C:\Nergica\Simutech\config.json --create-tags --dry-run`
  lists the missing tags and AF child attributes (under `af_root`); run it again without
  `--dry-run` to create them.
