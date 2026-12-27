# sptmod

A mod manager for SPT (Single Player Tarkov) that keeps the whole game directory in a git
repository, so every install, update, removal and profile change is a commit you can inspect.

## ⚠️ Prototype — back up your game directory first

sptmod is an early prototype. It writes into your SPT installation, creates commits, and replaces
and deletes files. **Make a full backup of the game directory before you point sptmod at it**, and
do not run it against an installation you cannot afford to lose.

Setup itself changes none of your files. It records the folder as it is at that moment, and you can
go back to exactly that state later: mods, settings, player profiles and SPT itself. Nothing earlier
can be restored, and files sptmod does not look after, such as the game client and logs, are not
part of it. This does not replace your own backup.

## What it is

- **Git-based.** `sptmod init` turns the SPT installation into a repository with a whitelist
  `.gitignore` that includes `<runtime>/user/mods/**`,
  `<runtime>/user/profiles/*.json`, `BepInEx/plugins/**`, `BepInEx/config/**`,
  and `BepInEx/patchers/**` (where `<runtime>` is detected per game version:
  `SPT_Runtime/` for 4.1+ or `SPT/` for 4.0), and for SPT 5 `<runtime>/user/patchers/**`.
- **Every install can be taken back.** Each mod is one commit with `Mod-*` trailers. Removing or
  disabling a mod deletes every file it owns, whichever of its versions brought it, and enabling
  it again puts the last active version back, edited settings included. Nothing is moved into a
  `.disabled` folder, the history is the state.
- **All or nothing.** A change that fails or is interrupted is undone, at the latest with the next
  sptmod operation. Settings files you edited inside a mod survive its updates.
- **Profiles are versioned along.** `sptmod snapshot` commits the player profiles and the
  BepInEx configs, and `sptmod check` reports mod content (items, traders, quests) that a
  profile still references before you remove a mod.
- **Mod lists are text.** `sptmod export` writes the active mods as text or JSON, `sptmod
  import` diffs such a list against your installation — useful to share a Fika server's mod set.
- **Linux and Windows.** No shell-outs beyond git, all paths via `pathlib`.

## Install

Download the package for your system from this repository's releases page:

| System | Package | Updates itself |
|---|---|---|
| Linux | `.AppImage` | yes |
| Linux | `.deb` | no — install the new version from the releases page |
| Windows | `.msi` | yes |
| Windows | NSIS `-setup.exe` | yes |

Requirements:

- On Linux, glibc 2.38 or newer, as in Ubuntu 24.04 or Debian 13.
- `git` on the `PATH`. On Windows, install [Git for Windows](https://git-scm.com/download/win) and
  keep the setup option *"Git from the command line and also from 3rd-party software"*. The `.deb`
  package declares `git` as a dependency.
- An SPT installation (version 4.0+) with either `SPT/` or `SPT_Runtime/` directory and
  `BepInEx/` directory.
- Optional: `unrar` or `bsdtar` (libarchive) on the `PATH` — needed only for mods that ship as
  `.rar`.

The Windows installers are not code-signed. SmartScreen shows *"Windows protected your PC"* (click
*More info* → *Run anyway*), and some antivirus products flag the download; both are the expected
reaction to an unsigned installer.

Every push is also built: the CI run's `bundle-ubuntu-24.04` and `bundle-windows-latest` artifacts
hold the packages of that commit, kept for seven days. They are unsigned test builds and cannot
update themselves.

### Updates

*Settings → Updates* shows the installed version and a *Check for updates* button that downloads and
installs a new release; afterwards the same section offers a restart into the new version. The app
also checks once on startup and then shows a line above the content that links to those settings — a
startup check that fails stays silent.

### From source

Requires Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). From a clone of this repository:

```sh
uv sync
uv run sptmod --help
```

To get an `sptmod` command outside the clone:

```sh
uv tool install .
```

## First run (CLI)

All local commands operate on the current working directory, so run them from inside the game
directory:

```sh
cd /path/to/SPT
sptmod init            # detect SPT and record the folder as it is now
sptmod sync            # fill the local Forge catalog cache
sptmod browse --compatible
sptmod install SAIN                            # from the Forge catalog
sptmod install --file ~/Downloads/SAIN-3.2.1.7z  # from a local archive
sptmod update --check
sptmod list
```

`sptmod status` explains what changed since the last commit, `sptmod history` shows the commit
log, `sptmod files NAME` the files of a single mod.

## First run (Tauri desktop app)

Build and run the Tauri v2 app:

```sh
uv tool install --editable .         # install sptmod CLI
cargo tauri dev                       # dev mode with hot reload
```

Or build a distributable binary (build the sidecar once first, see *Development*):

```sh
cargo build
cargo tauri build --debug -c src-tauri/tauri.bundle.conf.json   # drop --debug to optimize
```

The app uses native dialogs (folder picking, file operations) and communicates with `sptmod rpc`
commands. The UI asks for the game directory once, runs `init`, offers the mods that are already
there for adoption and names those it cannot manage, then shows the mod list with the tabs *All*,
*Installed*, *Not installed*, plus the side views *History*, *Profiles* and *Settings*. The import
section of *Settings* takes a pasted mod list as well as a local file path.

From the *Profiles* tab, you can launch the game with any readable profile. sptmod starts the SPT
server, waits until it is ready, signs you in, and launches the game client. The *Mods* view shows
a banner while the game is running and locks mod changes until you close it. The *Settings* page
has a checkbox to control whether the server shuts down when the game closes (default on).

## Migrating an existing modded installation

`sptmod init` records the whole folder, finds the mods that are already installed and offers to
adopt each one, so sptmod can list, disable and remove them:

```sh
cd /path/to/SPT
sptmod init          # asks per pre-existing mod
sptmod init --yes    # adopts all of them without asking
```

A mod that cannot be managed is named with the reason and stays as it is: a developer copy with its
own `.git` folder, a link, or a mod with unreadable files. Mods you do not adopt stay as they are and
do not get in the way. You can adopt them later; `sptmod status` lists them as "manually installed":

```sh
sptmod adopt BepInEx/plugins/SomePlugin.dll
sptmod adopt SPT/user/mods/some-server-mod --name SomeMod --version 1.0.0
```

Name and version come from the mod's `package.json`, otherwise from the folder or file name and its
main DLL. `--name` and `--version` override them. A version nobody knows is recorded as `0.0.0`.

### Getting updates for adopted mods

Only mods linked to the Forge get updates. sptmod suggests which Forge mod an adopted one looks
like, but never links it on its own, so a mod you changed yourself stays untouched:

```sh
sptmod links             # what the mods look like on the Forge
sptmod link --all        # link the clear matches, after asking
sptmod link MyMod 1234   # link to the Forge mod with that ID
sptmod unlink MyMod      # remove the link, or stop the suggestions
```

In the app the suggestions open after the setup and later with *Review* above the mod list. The
menu of each installed mod links it to any Forge mod or removes its link.

A mod you copy in by hand after the setup stops further mod changes until you adopt it or move it
away.

### Going back to the state at setup

```sh
sptmod restore-setup
```

It names the mods and profiles that go, change or come back, and asks first. The present state is
recorded before anything changes, and profiles that change or go are copied into the game's own
backups folder. In the app the same action is in *Settings → Game directory*. A folder that was set
up by an older sptmod version has no recorded state and cannot go back this way.

## Forge

The [Forge](https://sp-mod.com) API v0 is **public and read-only** — no account, no
login, no token. sptmod only reads from it: catalog listings, versions, dependencies and mod
downloads. Requests are throttled client-side and back off on HTTP 429.

`sptmod sync` mirrors the catalog into a SQLite cache in the sptmod configuration directory of
the current user (`forge-catalog.db`, e.g. `~/.config/sptmod/` on Linux and
`%LOCALAPPDATA%\sptmod\` on Windows). The cache is never written into the game directory. To
reset it, delete the file and run `sptmod sync` again. Mod favorites
(`favorites.json`) are also stored in the configuration directory and persist across
cache resets and game directory switches.

## Commands

| Command | What it does |
|---|---|
| `sptmod init [PATH] [--yes] [--spt-version]` | Validate the SPT directory, record it as it is, and adopt pre-existing mods. |
| `sptmod restore-setup [--yes]` | Go back to the state the game directory had at setup. |
| `sptmod install MOD [--version] [--force] [--yes]` | Install a mod from the Forge catalog with its missing dependencies, one commit each. |
| `sptmod install --file ARCHIVE [--name] [--version] [--force]` | Install mods from local `.7z`/`.zip`/`.rar` archives. |
| `sptmod update [NAME...] [--check] [--force] [--yes]` | Update installed mods to the versions Forge recommends; `--check` only reports them. |
| `sptmod move plan SOURCE` / `sptmod move start SOURCE [--yes]` | Move profiles and mods from an older SPT installation into the current one; the old one is only read. |
| `sptmod move waiting` | Which mods of the old installation are still missing here. |
| `sptmod list [--all]` | Active mods; `--all` includes disabled and removed ones. |
| `sptmod files NAME` | Files belonging to a mod. |
| `sptmod remove NAME [--force] [--yes]` | Delete the mod's files after the profile check. |
| `sptmod disable NAME` / `sptmod enable NAME` | Take a mod out of the game directory and bring it back. |
| `sptmod adopt PATH [--name] [--version]` | Let sptmod manage a mod folder or DLL that was installed by hand. |
| `sptmod links` | Suggest which Forge mods the mods without a link are. |
| `sptmod link NAME [FORGE_ID]` / `sptmod link --all [--yes]` | Link mods to the Forge, so they get updates. |
| `sptmod unlink NAME` | Remove the link of a mod or decline the suggestions for it. |
| `sptmod status` | Interpret the working tree: changed profiles, changed configs, manually installed mods. |
| `sptmod snapshot [-m MSG]` | Commit the player profiles and BepInEx configs. |
| `sptmod check` | Report mod content that the player profiles still reference. |
| `sptmod history [NAME]` | Commit history, optionally filtered to one mod. |
| `sptmod export [--format text\|json] [--client-only]` | Write the mod list; `--client-only` keeps the mods a Fika client needs. |
| `sptmod import LIST [--apply]` | Diff an exported list against the installation. |
| `sptmod sync [--full]` | Refresh the local Forge catalog cache. |
| `sptmod search QUERY [--compatible]` | Search the cached catalog. |
| `sptmod browse [--installed\|--available\|--all] [--compatible]` | List the cached catalog with the installed state. |
| `sptmod spt list` | List the SPT versions the game directory can change to, with the installed Escape from Tarkov build. A newer major version is listed as `new installation`. |
| `sptmod spt update VERSION [--yes]` | Change the game directory to a newer SPT version, or install the same one again to bring lost files back. Another major version is refused, because it needs a new installation. |
| `sptmod spt downgrade [VERSION] [--yes]` | Go back to an older SPT version, or undo the last SPT change when VERSION is omitted. The undo says what it takes back and is refused when it would not leave a complete SPT. |
| `sptmod version` | Print the version. |

## Known limitation

Metadata is read from a mod's `package.json`. Client-only mods that ship a bare DLL have none,
and installing an archive does not read the version out of the DLL, so `sptmod install --file` records
them without a version unless you pass `--version`.

## Development

Python:

```sh
uv sync
uv run ruff check
uv run ty check
uv run pyright
uv run pytest
```

Rust (Tauri desktop app):

```sh
cargo build
cargo test
cargo tauri dev                       # dev mode with hot reload
```

The app ships the Python core as a PyInstaller sidecar, declared as a bundle resource in
`src-tauri/tauri.bundle.conf.json`. That overlay is kept out of `src-tauri/tauri.conf.json` so that a
fresh checkout builds and tests before the sidecar exists; bundle builds merge it in with
`-c src-tauri/tauri.bundle.conf.json`. Build the sidecar with:

```sh
uv sync --group build
uv run pyinstaller packaging/sptmod.spec --noconfirm --distpath src-tauri/sidecar \
  --workpath packaging/build
```

It lands in `src-tauri/sidecar/sptmod/` (untracked). A bundle build passing the overlay copies it
into the package; `cargo tauri dev` resolves no resources and runs against `sptmod` on the `PATH`. A
shipped app prefers the binary named by `SPTMOD_CLI`, then this sidecar, then `sptmod` on the `PATH`.

Frontend (SvelteKit, Svelte 5 runes, TypeScript, static adapter):

```sh
cd frontend
pnpm install
pnpm dev        # dev server on :5173
pnpm check      # svelte-check
pnpm test       # vitest
pnpm build
```

The API types in `frontend/src/lib/api/types.ts` are generated from the RPC schemas; regenerate
them with `pnpm gen:api` after changing service functions or request/response models, and keep
`invoke` and `listen` confined to `frontend/src/lib/api/transport.ts`.

## Release

Bump the version in `pyproject.toml` (`[project].version`), `src-tauri/Cargo.toml`
(`[package].version`) and `frontend/package.json`. `pyproject.toml` is the source of truth:
`tests/test_version_agreement.py` asserts that `sptmod version` reports it, and
`.github/workflows/release.yml` refuses to build a tag whose name, crate version or frontend
package version disagrees with it. `src-tauri/tauri.conf.json` deliberately carries no `version`
key and inherits the crate's; the workflow refuses a config that adds one.

Then tag and push:

```sh
git tag vX.Y.Z
git push origin vX.Y.Z
```

`.github/workflows/release.yml` builds Linux and Windows one after the other and uploads the
installers plus the updater manifest `latest.json` into a **draft** GitHub release. Publish that
draft — the updater endpoint reads the latest published release.

Before building, the workflow checks the updater configuration: `plugins.updater.endpoints` must
name the repository the tag was pushed to, `plugins.updater.pubkey` must not be the placeholder key
that was once committed here, and the `TAURI_SIGNING_PRIVATE_KEY` secret must be set. Each of those
would otherwise produce installers that no installed app can update from.

### Signing key

Update packages must be signed, otherwise installed apps reject them. The key pair for this
repository was generated with

```sh
cargo tauri signer generate -w _data/release/sptmod-updater.key -p ''    # empty password
```

and its public half is committed in `plugins.updater.pubkey`. The private half stays in
`_data/release/sptmod-updater.key`, which is untracked — keep a copy offline. Without that key no
future release can be signed for the apps already installed, and they can never update again.

### One-time setup before the first release

- Create the GitHub repository named by `plugins.updater.endpoints` in `src-tauri/tauri.conf.json`
  and add it as the `origin` remote.
- Add two repository secrets: `TAURI_SIGNING_PRIVATE_KEY` (the whole content of
  `_data/release/sptmod-updater.key`) and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` (empty).
