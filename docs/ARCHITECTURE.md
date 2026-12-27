# sptmod — Architecture and Session Context

This document is the authoritative context for anyone (human or AI session)
picking up this project fresh. It describes the ACTUAL state of the code,
including every place where reality forced a deviation from the original
specification. Read order for a new session:

1. This file (current truth).
2. `docs/FORGE_API.md` (verified Forge API contract; supersedes HANDOFF §3a).
3. `docs/HANDOFF.md` (product specification in English; History section lists
   changes from the original German version; conflicts defer to this file or
   FORGE_API.md).

## What sptmod is

A mod manager for Single Player Tarkov (SPT) that turns the game directory
into a git repository with a whitelist `.gitignore`. Every mod install is one
commit with structured trailers. Removing or disabling a mod is a commit that
deletes the files the mod owns; enabling it is a commit that puts its last
active files back. Player profiles are versioned together with mods so both roll
back as one. Git is the only source of truth about the installation — there
is no separate registry. Targets Linux and Windows; git must never surface in
user-facing language (the Windows audience does not know git).

Stage 1 (this repo): Python core + typer CLI + Tauri desktop app (RPC) + Svelte 5
frontend. Stage 2 (not started): port core+CLI to Rust. **The pytest suite is
the specification for that port** — this is why tests are strict, black-box,
and more important than any individual implementation choice.

## Repository layout

```
src/sptmod/
  core/                 pure business logic; knows neither CLI nor HTTP
    errors.py           typed exception hierarchy (single source of failures)
    models.py           shared dataclasses, trailer key constants, Progress protocol
    game_dir.py         GameLayout detection, SPT version chain, process check
    launch/
      __init__.py       facade: the launch names the rest of the tree uses
      launcher.py       one launch: the server, the sign-in, the game client
      spawn.py          starting server/client/watcher in the official launcher's environment
      client_files.py   SPT 5.0: patching the game files, clean-up before a start, putting the originals back
      bundles.py        SPT 5.0: fetching the mod files of the server that are missing here
      first_start.py    what the files an SPT 5.0 game writes tell about its start
      watch.py          waiting for the game to close, cleanup afterwards
      state.py          the launch state file and the launch log of a game directory
      status.py         what of an installation runs, and closing it again
      process.py        starting, finding and closing the processes of a launch
    child_environment.py  the player's own environment for every started program
    sptserver.py        SPT launcher API of this machine or a Fika host (address, ping, profiles, login, mod files)
    repo.py             THE git layer; the ONLY module allowed to use subprocess
    git_settings.py     the settings and variables every git call gets
    durable.py          flushing what was written to the disk
    records.py          what the history records: file entries, commits, trailer text
    whitelist.py        the text of the whitelist `.gitignore`
    ownership.py        who owns which file, replayed from the history
    change.py           switching the game directory to a new state, rollback, recovery
    archive.py          extraction (.7z/.zip/.rar), traversal guard, anchor search
    assembly.py         identifier, name, version and SPT range a mod's DLL declares
    modmeta.py          package.json parsing, trailer mapping, npm-style semver
    conflicts.py        file/DLL/dependency/SPT-version checks (HANDOFF §6)
    profile/
      __init__.py       facade: the names the rest of the tree uses
      nodes.py          JSON container primitives (lookup, hits, filtered removal)
      ids.py            a mod's content IDs collected from the db files it owns (§7)
      vanilla.py        the content IDs SPT ships itself, which no cleanup touches
      files.py          profile files: listing, parsing, summaries, atomic write
      categories.py     the residue category table: finder/remover pair per container
      scan.py           residue detection over mods and profiles, document cleanup
    modsets.py          mod set store: one JSON document per user, keyed by game directory
    moves.py            what was moved into a new installation, in the same shape and place
    localsources.py     local mod source store: the project folders of one user
    fika.py             Fika role store (tolerant), canonical host address
    installation/       a new installation from the player's own game
      __init__.py       package docstring only
      live_client.py    finding and reading the live game, its ConsistencyInfo
      copying.py        copying it, sharing data where the file system can
      unfinished.py     the folder it is built in: state, lock, cancel, publishing
      patches.py        SPT's list of patches and their documents, read as untrusted input
      patching.py       applying one patch to the copy, every result proven
      route.py          choosing the patches for a newer game and fetching them
      release.py        unpacking and checking the release for it
    services/           all user-facing operations as pure functions
      __init__.py       facade: the service functions and their result types
      common.py         shared constants, repo mod lookups, layout path translation
      state.py          status, history, snapshot, installability guard
      gamedir.py        directory browsing/locating, init, SPT version, launch
      profiles.py       profile listing, residue detection, cleanup
      lifecycle.py      remove, disable, enable, adopt
      links.py          suggest, confirm and remove the link of a mod to the Forge
      removal.py        what goes and what comes back when a mod leaves
      kept_files.py     how files the player or the game created come back with their mod
      introduction.py   the state at setup: recording it, reading it, what was left alone
      adoption.py       what a mod already in the folder is adopted as, or why not
      restore.py        plan and carry out the return to the state at setup
      install_archive.py  install from a local archive, archive metadata
      install_forge.py  Forge install planning and execution
      update.py         update discovery and application
      update_files.py   what an update does with every file and edited setting of a mod
      catalog.py        catalog sync/search/browse, mod details, favorites
      transfer.py       export and import of mod lists
      modsets.py        mod set CRUD, sharing, profile binding, plan and apply
      localsources.py   register project folders, read the mods they offer, install one
      fika.py           Fika role of a game folder, profiles of its host
      spt.py            list and apply a published SPT release
      spt_undo.py       describe and undo the last SPT change
      new_installation.py  find the live game, plan, create, continue and cancel a new installation
      move.py           plan and carry out the move from an older installation, what is still missing
    workspace.py        staging dir for downloads/extraction, apply lock
    favorites.py        list and persist per-user favorited mod IDs
    forge/
      __init__.py       package docstring only
      client.py         the ONLY module allowed httpx for the Forge; Forge v0 client
      models.py         the Forge API dataclasses (no httpx, pure data)
      parse.py          tolerant JSON-to-dataclass coercion for Forge payloads
      catalog/          SQLite cache (config dir), sync/search/classify
        __init__.py     facade: CatalogStore and the names callers import
        schema.py       DDL, the MOD_COLUMN_MIGRATIONS ALTER list, default db path
        rows.py         row <-> dataclass mapping for the cached tables
        store.py        the CatalogStore itself: sync, search, browse, favorites
      cache.py          persistent archive cache (download resumption, LRU)
      download.py       streaming downloads, cache hit/resumption, size verification
      thumbnails.py     persistent thumbnail cache; fetches images with the Referer the host demands
      resolve.py        install plans over /mods/dependencies
      matching.py       which Forge mods an installed mod could be
    sptrelease/
      __init__.py       package docstring only
      client.py         the ONLY module allowed httpx for the SPT release source and SPT's mirrors
      cache.py          the stored release listing (one JSON file per set of sources)
      listing.py        the stored or freshly read releases; `installable_releases`
      download.py       `download_release`, `download_mirror_file`: files checked against their checksum
      apply.py          pure path/version logic of a release (include set, stale set,
                        completeness, required client build, version comparison)
  watch.py              process entry for detached game watcher
  cli/                  typer adapter; exceptions -> exit codes; rich tables
    __init__.py         imports every module below for its command-registration
                        side effect; that import order fixes `sptmod --help`
    base.py             the typer `app`, shared error handling, progress printing
    mods.py             install, update, list, files, remove, disable, enable, adopt
    links.py            links, link, unlink
    repo.py             status, snapshot, export, import
    sources.py          sync, search, browse
    spt.py              the `sptmod spt` group: list, update, downgrade
    local.py            the `sptmod local` group: add, list, remove, install
    gamedir.py          version, init, restore-setup
    new_installation.py the `sptmod new` group: games, create, cancel
    move.py             the `sptmod move` group: plan, start, waiting
    reports.py          check and history
    rpc.py              hidden `sptmod rpc <name>` entry point
    watch.py            hidden `sptmod watch <dir>`, the watcher of the packaged build
  server/
    __init__.py         RPC and OpenAPI dispatch package
    rpc.py              hidden CLI command `sptmod rpc <name>` (RPC stdin/stdout)
    schemas/            Pydantic mirror of the core dataclasses (THE contract)
      __init__.py       facade: the contract names, re-exported unchanged
      base.py           the base model every contract model derives from
      mods.py           models mirroring mods, profiles and the catalog
      requests.py       request/response models of the mod, profile and catalog functions
      modsets.py        mod set models and the models of their service functions
      localsources.py   local mod source models and the models of their service functions
      links.py          Forge link models and the models of their service functions
      runtime.py        Fika, game launch and SPT release models
      installation.py   new installation models and the models of their service functions
      move.py           models of the move to a new installation and of its service functions
    errors.py           RPC error mapping and exit codes
    dump_openapi.py     python -m sptmod.server.dump_openapi openapi.json
src-tauri/              Tauri v2 desktop app
  src/
    lib.rs              Tauri builder, plugin registration, command generation
    main.rs             application entry point
    rpc.rs              #[tauri::command] generic invoke handler
    driver.rs           spawns `sptmod rpc <name>` as child process
  tests/
    rpc_driver_tests.rs   with mocked subprocess
    rpc_e2e.rs            against the real CLI on a synthetic game folder
  tauri.conf.json       bundle targets, updater endpoint and pubkey
  tauri.bundle.conf.json bundle-only overlay declaring the sidecar resource
  sidecar/              PyInstaller output, untracked, declared as bundle resource
licenses/               notices of the projects sptmod rebuilds parts of; packed into the bundle
packaging/              freezing the Python core for the desktop bundle
  sptmod_entry.py       PyInstaller entry point (calls sptmod.cli.main)
  sptmod.spec           one-dir build named sptmod, console mode, UPX off
.github/workflows/
  ci.yml                Python/frontend/Rust gates plus sidecar and app matrices
  release.yml           v* tag -> signed bundles in a draft release
tests/                  Python test suite
  conftest.py           git isolation, process-scan guard, game dirs, repos
  fixture_types.py      fixture Protocols for typing
  fixtures_forge.py     Forge client/catalog fixtures (pytest_plugins)
  fixtures_launch.py    launch stubs and process helpers (pytest_plugins)
  fixtures_moving.py    an old and a new installation with a Forge (pytest_plugins)
  fixtures_profile.py   profile document builders (pytest_plugins)
  fixtures_rpc.py       `sptmod rpc` round-trip fixtures (pytest_plugins)
  fixtures_spt.py       SPT release source and archives (pytest_plugins)
  forge_install_env.py  seeded catalogs, dependency nodes and download mocks
  forge_json.py         Forge API mock payload builders
  fault_injection.py    kills or hinders an operation at every step it takes
  game_sequences.py     whole-folder comparison, a multi-release Forge, legacy histories
  introduction.py       calls setup and the return to it through `sptmod rpc`
  moving.py             the old and the new installation behind `fixtures_moving`
  modded_installations.py  installations with one specimen of every kind of mod
  github_json.py        SPT release source mock payload builders
  launch_helpers.py     launch respx routes, progress capture, poll-until helper
  pe_builder.py         PE file assembly helpers
  profile_cleanup_corpus.py  content IDs and profiles of the cleanup tests
  spt_database.py       a minimal SPT database for the cleanup tests
  spt_installation.py   complete SPT installations and releases for both layouts
  data/bcj2-*.7z        committed BCJ2 7z samples (py7zr cannot read them)
  test_sptrelease_client.py  release source parsing and failures
  test_services_spt_*.py  releases, apply, refusals and undo of an SPT release
  test_cli_spt.py       `sptmod spt list|update|downgrade`
  test_version_agreement.py  the version single-source rule
  test_*.py             individual test modules
blackbox/               drives any sptmod binary as a process; imports nothing from sptmod
apptest/                drives the packaged desktop app through WebDriver
Cargo.toml              workspace (members: src-tauri)
typings/                local stubs for untyped packages
  rarfile.pyi           stub for rarfile (rar support)
  libarchive.pyi        stub for libarchive-c (BCJ2 7z fallback)
frontend/               SvelteKit, Svelte 5 runes, adapter-static, no SSR
  src/lib/index.ts           re-exports of public API
  src/lib/updateall.ts       bulk update orchestration
  src/lib/gamedir.ts         game directory path resolution
  src/lib/launch.ts          game launch UI logic (localStorage toggle, buttons, poll cadence)
  src/lib/spt.ts             SPT version logic (compare, state, apply check, confirmation
                             texts, startup notice, dismissal storage)
  src/lib/theme.ts           theme preference (system|light|dark), localStorage, apply
  src/lib/window.ts          window chrome (minimize/maximize/close) — Tauri boundary
  src/lib/updater.ts         version, update check/install, relaunch — Tauri boundary
  src/lib/updatestate.ts     update state machine, progress and wording (pure)
  src/lib/styles/tokens.css  design tokens; light on :root, dark on [data-theme='dark']
  src/lib/styles/base.css    reset, native controls, global utility classes
  src/lib/api/transport.ts   the app's `rpc` invoke() and progress listen() site
  src/lib/api/types.ts       GENERATED from openapi.json — never hand-edit
  src/lib/api/client.ts      typed wrappers per RPC function
  src/lib/modfilter.ts       filter and sort predicates; schema for chips, categories
  src/lib/filterstate.ts     module-scope filter state (survives route nav, not restart)
  src/lib/modsets.ts         mod set rows, options, plan summary, missing-mod install targets
  src/lib/fika.ts            role options, canonical host address, host label, address error
  src/lib/thumbnails.ts      thumbnail loading: session cache, coalesced batches, in-memory LRU
  src/lib/warnings.ts        what operations that worked still have to say
  src/lib/forgelinks.ts      selection, search and texts of the Forge link dialog
  src/lib/newinstallation.ts the one running creation of an installation, which outlives its screen
  src/lib/moveinstallation.ts the one running move into the open installation, which outlives its screen
  src/lib/components/        SetupScreen, ModsView, UnmanagedMods, LinkDialog, UnlinkDialog, ModRow,
                             Dialog, ModSetEditor, ModSetDialog
  src/routes/+layout.svelte  app shell: top bar, nav tabs, window controls
  src/routes/                / (setup or mods), /history, /profile, /settings
  tests/                     component and route tests (own vitest config, happy-dom)
docs/HANDOFF.md         product specification (English; History lists changes)
docs/FORGE_API.md       verified API reference (canonical host sp-mod.com)
docs/design/            UI redesign brief, Stripe reference, README of omissions
openapi.json            committed contract dump; frontend types derive from it
_data/mods/             untracked corpus of 21 real mod archives for local runs
```

## Hard invariants (enforced by review and tests)

- `subprocess` only in `core/repo.py` (git operations, always captured and
  waited) and `core/launch/` (detached game/server processes that outlive the
  call) — one area per concern.
- Every started program gets its environment from `core/child_environment.py`.
  The packaged app runs with library and search paths pointing at its own
  bundle (PyInstaller, and the AppImage launcher on top of it), which break git,
  the server and umu. They see the player's own values instead. From source the
  environment is passed on unchanged.
- `httpx` only in `core/forge/client.py` (read-only Forge API with throttling),
  `core/sptserver.py` (an SPT server — this machine's or a Fika host's — with a
  self-signed cert and zlib bodies, for SPT 5.0 also its mod files) and `core/sptrelease/client.py` (the SPT
  release sources on api.github.com, anonymous, one GET each, and the manifests on SPT's mirrors) — one module per
  remote service. The release *archive* is downloaded through `ForgeClient.stream`,
  which takes an arbitrary URL, so no fourth module appears.
- Core raises typed exceptions only; no print/logging outside cli/ and server/.
- One API contract, four transports: service function ↔ `sptmod rpc <name>`
  ↔ Tauri `#[tauri::command] rpc()` ↔ camelCase wrapper in client.ts. Guarded
  by tests: route-per-function, schema-parity, error-mapping completeness in
  `tests/test_rpc_contract.py`; contract drift detection in `tests/test_dump_openapi.py`.
- Contract change loop: edit schemas → `uv run python -m sptmod.server.dump_openapi
  openapi.json` → `pnpm gen:api` in frontend/ → fix client.ts/test literals.
- Three sanctioned Tauri boundaries in the frontend, nothing else imports
  `@tauri-apps/*`: `src/lib/api/transport.ts` is the only site of the app's
  `rpc` `invoke()` and progress `listen()` (`subscribe()` returns
  `Promise<unsubscribe>`); `src/lib/window.ts` covers window chrome only
  (`getCurrentWindow()`: minimize, toggle maximize, close, is-maximized) and
  never calls `invoke('rpc', ...)`; `src/lib/updater.ts` covers self-update only
  (`getVersion`, the updater plugin's `check`/`downloadAndInstall`, the process
  plugin's `relaunch`), with all of its decision logic in the import-free
  `src/lib/updatestate.ts`.
- All paths via pathlib; no Linux-only assumptions.
- English in every generated artifact.
- User-facing text never uses git vocabulary (see auto-snapshot below).
- A mod name means the mod spelled exactly like it. Another casing counts only when
  no active or disabled mod is spelled that way, so two mods whose names differ only
  in casing are never mistaken for each other (`resolve_mod`, `resolve_active_mod`
  and `resolve_present_mod` in `services/common.py`, `findByName` in `modsets.ts`).

## Game directory model (deviates from HANDOFF — verified against reality)

- Layouts: SPT 4.1+ uses `SPT_Runtime/` as the server dir, 4.0.x used `SPT/`,
  3.x was flat (rejected with a clear message). `game_dir.detect_layout`
  returns a `GameLayout`; ALL paths (mods, profiles, whitelist, install
  targets) derive from it. `BepInEx/` is layout-independent, sits in the root.
- SPT 5 keeps the runtime folder of 4.1, but its client is built with IL2CPP.
  `GameLayout.is_il2cpp` says so when any of `GameAssembly.dll`,
  `BepInEx/core/BepInEx.Unity.IL2CPP.dll` or `BepInEx/plugins/sptushonka`
  exists (`whitelist.is_il2cpp_dir`). No version number is asked.
- `SPT_Runtime/user/patchers/<ModGuid>/` holds server prepatchers of mods: one
  JSON file with enum values each. The server applies every folder there at its
  start, whether the mod is in `user/mods` or not, and refuses to start on one
  without exactly one JSON file. In a folder of SPT 5 it is a mod location like
  `user/mods` (`GameLayout.server_mod_dirs`), so a prepatcher goes and comes with
  its mod. SPT 4.1 loads them too, but there sptmod leaves the folder alone:
  files that are there already would count as copied in by hand and block the
  next operation.
- The server of SPT 5 loads no server mod at all when one of them declares a range
  of SPT versions the installed one is not in. Installing or updating such a mod is
  therefore refused there unless forced (`conflicts.check_server_mods`), whatever the
  Forge says. The range is the literal behind the property `SptVersion` in the DLL;
  `core/assembly.py` finds its field by name in the .NET metadata. A DLL that sets the
  property in another way counts as unknown and is installed. In folders of SPT 4 a
  range that does not fit stays a warning and is read from `package.json` only.
- 4.x `core.json` has NO `sptVersion` field. Version chain:
  core.json → PE version resource of `SPT.Server.exe` (stdlib reader, 8 MB
  read cap) → stored answer in the game repo's git config key
  `sptmod.sptversion`. An explicitly passed version (CLI `--spt-version`, API
  param) short-circuits the chain and is stored. CLI/UI prompt exactly once
  when nothing resolves — BEFORE `git init` runs.
- Setting a folder up, adopting mods and going back are described in "Setup and
  the way back".
- SPT's own client files (`BepInEx/plugins/spt/`,
  `BepInEx/patchers/spt-prepatch.dll`, and `BepInEx/plugins/sptushonka/`,
  `BepInEx/patchers/sptushonka-prepatch.dll` since SPT 5) are never adoption
  candidates; they belong to the baseline commit (constant
  `SPT_OWN_CLIENT_PATHS`, the same in every layout). A commit that adopted one
  of them, made by an sptmod that did not know SPT 5, counts as SPT's: the "mod"
  is not listed (`mods_in`) and owns nothing (`ownership.py`). If that version
  also switched it off and its files are gone, `ensure_installable` refuses with
  a `ConflictError` that points to the return to setup.

## Git layer specifics

- The HANDOFF §5 whitelist gitignore does NOT work verbatim under real git
  (`!dir/` re-includes only the directory entry). `repo.gitignore_whitelist`
  generates per-layout patterns with `**` re-inclusions, including
  `BepInEx/patchers/**`.
- The whitelist tracks the SPT program set too, so an SPT update is one commit
  and so is its undo: `!<runtime>/*` covers every file directly in the
  runtime directory (executables, `.dll`, `.so`, `.json`, `.xml`),
  `!<runtime>/SPT_Data/**` the static release data (including the ~670 MB
  `database/`), `!BepInEx/core/**` the BepInEx runtime an SPT release ships,
  and the four root-anchored patterns `!/winhttp.dll`,
  `!/doorstop_config.ini`, `!/.doorstop_version`, `!/LICENSE-*.txt` the
  Doorstop loader and the bundled licences (the leading `/` keeps them in the
  game root instead of matching at any depth), while
  `<runtime>/SPT_Data/**/cache|logs/` and the unchanged `<runtime>/user/*`
  re-ignore keep caches, logs, certificates, profile backups and `.sptmod-*`
  out. Re-including a directory entry alone tracks nothing, so subdirectories
  no line re-includes stay invisible.
- A folder of SPT 5 gets seven more lines (`WHITELIST_IL2CPP`): `/version.dll`,
  everything in `/dotnet/`, the zip directly in `BepInEx/unity-libs/`, and
  `<runtime>/user/patchers/**` of the mods.
  BepInEx unpacks that zip next to it at the first start; those DLLs, `interop/`,
  `cache/` and the logs stay ignored. The text for SPT 4 is unchanged to the
  byte, so a managed folder gets no new commit, and a player's own `version.dll`
  or `dotnet/` stays invisible there.
- `game_dir.is_game_program_path` was widened in lockstep with the whitelist —
  otherwise the newly visible files land in `other_untracked` and block every
  mod operation. It answers true for a file directly in the runtime directory,
  anything below `<runtime>/SPT_Data`, SPT's own client paths
  (`BepInEx/plugins/spt/`, `BepInEx/patchers/spt-prepatch.dll`), anything below
  `BepInEx/core/`, the four loader files in the game root and, with
  `is_il2cpp`, the places `WHITELIST_IL2CPP` adds. The root loader
  files match case-sensitively, byte for byte like the whitelist patterns git
  applies; the SPT client paths keep their case-insensitive match.
- A `.gitignore` the player wrote is never rewritten and blocks nothing. The
  whitelist sptmod writes starts with `*` and `!.gitignore`, which tells the two
  apart.
- Migration of an existing repository: `Repo.write_whitelist` rewrites its own
  `.gitignore` whenever it differs from `gitignore_whitelist(...)`, and both
  `status()` and `ensure_installable` call it before they look at the tree
  (`ensure_installable` before its `is_clean()` fast path, which would
  otherwise never see the newly visible files). The program files then surface
  as untracked; `status` classifies them via `game_dir.is_game_program_path`
  under `game_files_changed` — never as `other_untracked`, never as a
  `ManualMod` adopt hint — so they do not block. The next mod operation records
  them, together with the rewritten `.gitignore`, in a commit of their own,
  `snapshot: program files recorded`. It applies exactly when the server program
  is there and was never recorded, and it is no version change, so the SPT undo
  never selects it. The same goes for a folder of SPT 5 whose BepInEx core was
  recorded without `version.dll` (`lacks_il2cpp_files`): an older sptmod set it
  up. A rewritten `.gitignore` with nothing else to record goes there as well.
  Untracked files below mod prefixes keep their adopt
  behaviour.
- Before any git call, `repo.ensure_git_available()` checks that git exists and
  runs (`shutil.which` plus one `git --version` probe, remembered per process;
  `recheck=True` probes again). Without it every entry point raises
  `GitMissingError` (`GIT_MISSING`, CLI exit 17) carrying the install hint.
  It is deliberately no `GitError` subclass, so the handlers that rewrite a
  failed git call into an operation-specific message cannot swallow it; the
  setup screen offers the download link through the opener plugin
  (`frontend/src/lib/githint.ts`).
- Every git call names the repository and the game directory explicitly, drops
  the inherited `GIT_*` variables that could point it elsewhere, and carries its
  own settings (`SETTINGS` in git_settings.py): no line ending conversion, no user
  ignore or attributes file, no hooks, no signing, long paths on Windows, and
  the sptmod identity. A user's or machine's git configuration therefore changes
  nothing. Calls run with `GIT_OPTIONAL_LOCKS=0`, so a status query never blocks
  an operation.
- Files are recorded and written back byte for byte. `.git/info/attributes`
  overrules every `.gitattributes` a mod ships; it is written when it is
  missing. Untracked files are listed by the whitelist sptmod would write, so a
  `.gitignore` of the player or of a mod neither hides nor shows anything. Files below a `.git` folder in an archive are not
  installed, because git cannot record them.
- Commits are built from stored objects (`hash-object`, `update-index` on a
  separate index, `write-tree`, `commit-tree`) and `HEAD` moves last. The
  trailers are part of the message from the start, so there is no commit without
  them.
- Trailers are read via `git log --format=%(trailers:...)`; never regex over the
  body. Trailer values reject `\n`/`\r` (injection guard). Keys per HANDOFF §5.
- `commit(paths=…)` records only those paths and raises `GitError` when they did
  not change; `status()`/`is_clean()` see the index column. `show_file_content`
  raises `GitError` on content that is not UTF-8.
- Mod state = the youngest commit carrying the mod's `Mod:` trailer; the
  describing metadata comes from the youngest FULL-trailer commit, because the
  commits of `disable` and `remove` carry only `Mod` + `Mod-State`. `enable`
  writes the full set again with `Mod-State: enabled`.

## File ownership and the switch

`core/ownership.py` answers which mod owns a file. `core/change.py` takes the
game directory from one complete state to the next; every mod operation, SPT
change and profile cleanup that writes game files goes through it.

### Who owns a file

`read_ledger` replays the history up to a commit, oldest first, over the server
mod directories, `BepInEx/plugins`, `BepInEx/patchers` and `BepInEx/config`. Per path
it keeps a stack of layers: the owner, the content last recorded while the layer
was on top, and the content the mod itself delivered. The top layer is the
owner. An empty owner stands for content no mod accounts for. Nothing is stored;
git stays the only truth.

- Installing, updating and enabling put the mod on top of every file they write.
  Disabling and removing take its layers out.
- A snapshot changes the content of the top layer and never the owner, so
  securing a mod's settings takes nothing away from the mod.
- Two changes of hands leave no difference in a commit, so trailers name them,
  each as a JSON list on one line and only when the list is not empty.
  `Mod-Shared-Files` lists files the mod ships that were there already with the
  same bytes; the mod goes on top of them. `Mod-Dropped-Files` lists files an
  update no longer ships that stay in place for somebody else; the mod's layer
  goes.

What the operations do with it:

| Operation | Files |
|---|---|
| `remove_mod`, `disable_mod` | Deletes every file the mod owns, whichever of its versions brought it, and the folders inside its own folder that end up empty. Runtime data leaves the folder too and is kept. What lay beneath comes back when no mod or an active mod put it there. |
| `enable_mod` | Writes the files the mod owned right before it was disabled, edited settings included, and puts back the runtime data kept in the folders it uses. |
| `update_mod` | Writes the new files and deletes owned files the new version does not ship; what lay beneath comes back as above. `BepInEx/config/` stays. |
| `install_from_archive` | Writes the archive's files. Puts back the runtime data kept in the folders it uses. Another mod's file needs `force`, identical or not, and so does an active mod of the same name in other files. A removed or disabled mod's own unedited leftovers do not. |

A mod beneath another one with the same bytes hands the file over: removing,
disabling or updating it leaves the file to the mod on top, and enabling it joins
the layers. With different bytes, removing, disabling and enabling raise
`ConflictError` naming the other mod. Runtime data is taken out only of folders in
which no other active mod owns files, and never includes files that were there at
setup and were not adopted.

**Runtime data.** Files the player or the game created in a mod's folder (presets,
caches) are recorded nowhere while the mod is active. Disabling and removing record
them in a step of their own, `snapshot: files kept of <mod>`. The step taking the mod
out deletes them and names them in the trailer `Mod-Kept-Files`, a JSON list like the
ones above. A file or folder that cannot be read refuses the operation.

Kept files belong to their folder, not to the name of a mod. Enabling or installing
a mod puts back every kept file in the mod folders it uses, whichever mod the file
was kept with and however the folder was spelled then, and leaves the folders of other mods alone (`services/kept_files.py`).
Its commit names the original paths in the trailer `Mod-Returned-Files`. Replaying both
trailers tells what is still kept (`ownership.still_kept`). The files are unrecorded
again, so an update does not delete them. In a folder no mod uses they would count as
copied in by hand, so they stay kept. Where another file is in place, compared without regard to casing, that
one stays and the kept one becomes `<name>.kept`; identical content is skipped but
counts as returned. A path kept several times returns with all its versions: the newest
takes the place, the older ones come back next to it in the same way. Enabling and installing name the files still kept that left with a
mod of this name, in `kept_files` or `warnings`. An update brings nothing back.
Histories without the trailers bring nothing back either.

**Files nobody manages.** When an install or update goes into a mod folder that
holds files nobody manages, all of them are recorded first as `snapshot: files
<mod> is put over`; in a folder an active mod uses, only the ones that are
replaced. That is a step of the same switch, and removing the mod leaves or brings
back all of them. A file among them that cannot be read refuses the install,
because it could not be brought back. Replacing files still needs `force`.

**Settings in `BepInEx/config`.** Files an archive ships below `BepInEx/config` are
not installed, because the player's settings live there. A warning of the install
or update names them. The CLI prints the warnings of a successful install or
update, and the Mods view shows them above the list.

**Blocked updates.** `check_updates` and `update_mod` ask the Forge about all active
mods, because any of them can block an update, and report only the mods asked for.
A blocked update is therefore never installed.

**Edited settings.** An update keeps a settings file whose content differs from
what the mod delivered, without `force`, and warns when the new version ships
another default. Settings files are `.json`, `.jsonc`, `.json5`, `.cfg`, `.ini`,
`.toml`, `.yaml`, `.yml`, `.xml`, `.txt` and `.conf`, never `package.json`. For
an adopted mod the delivered content is unknown. There only `.cfg`, `.ini`,
`.toml` and `.conf` count as edited, and the other suffixes where the file name
or a folder inside the mod contains `config`, `cfg` or `setting`; never anything
below a `db` folder. Edited settings move along when the new version keeps the
file at the same path in another spelling, or when exactly one dropped and one
new file share the name, and only to a path that counts as settings by the same
rule. The moved content is recorded as `snapshot: settings of <mod> carried over`,
and a warning names both paths. Edited settings without a new place are named in a
warning.

When two mods ship the same settings file with the same default, the edited content
counts for both. It stays when the mod on top is removed, disabled or updated to a
version without the file, and then belongs to the mod beneath. It also stays when
the mod beneath is updated and still ships that default.

**Leftovers of older versions.** Older versions could leave files of a disabled
or removed mod in place. `ensure_installable` deletes them in one commit per mod
with the mod's unchanged state. It leaves them alone when one of them was edited,
when an active mod owns files in the same folder, or when a mod active now was
installed, updated or enabled after they appeared.

### How an operation switches over, commits and recovers

`apply_change` takes a list of steps, each of which becomes one commit:

1. The complete new state is stored in the repository: the file contents and the
   chain of commits. Nothing points at them yet, and no game file has changed.
2. The state before is stored as well, including files that were never recorded
   and will be overwritten or deleted.
3. The new files are written to `.git/sptmod/staged/`, the disk is flushed, and the marker
   `.git/sptmod/operation.json` names the operation and both states.
4. Files are deleted, emptied folders are removed (never the mod roots), and the
   staged files are moved into place one by one. A file that replaces
   another one gets the permission bits of that one; only the execute bit follows
   what was recorded.
5. The index and then `HEAD` move to the last commit, and the marker goes.

The disk is flushed (`core/durable.py`) after the marker is written, before and
after `HEAD` moves, and before and after the marker goes, so a power cut never
keeps a later step and loses an earlier one. On Linux that is one `syncfs`, on
Windows an `fsync` of the staged files plus git's own `core.fsync`. Snapshots,
adoption and setup get the flushes around `HEAD` from `Repo.move_head`.

A failure in steps 3 to 5 puts the previous files back at once. A refused write
raises `ModFileWriteError`, or `SptReleaseWriteError` for an SPT change, with the
file and the reason. When putting them back fails as well, the marker stays and
the message says that the files come back with the next thing done in sptmod.

`recover` runs whenever the apply lock is taken, before the operation itself, and
`launch_profile` takes the lock for it when a marker is there. If `HEAD` is
already at the new commit, it only cleans up. Otherwise it restores the state
before. The operation is refused with `GameRunningError` while the game runs.

- A file that is in both states and holds a third content was changed since and
  stays. A file the switch had deleted comes back in any case, except a player
  profile that exists again with other content: that is the player's progress.
- What somebody put where a deleted file comes back, or where one of its folders
  has to be, is renamed to `<name>.kept` (`.kept2`, ...), never deleted. The
  recovery is completed and the marker cleared; then one `ModFileWriteError`
  names the interrupted operation and the kept files. The requested operation is
  not run, and the next call works. Putting files back at once after a failure
  names them in its error too. An interruption that kept nothing aside is silent.
- `apply_change` refuses with a `ConflictError`, forced or not, when a file it
  would write or delete lies in a folder that is a link. Undoing a change leaves
  such places out and names the links in the same message.
- `status` leaves untracked files with such a name, or in a folder of such a
  name, out of the report (`is_kept_aside`), so they neither block an operation
  nor are recorded by a snapshot.
- A marker that cannot be opened stops the operation with a message to try again
  and changes nothing. One written on top of another commit than `HEAD` is
  outdated and is only cleaned up.
- Damaged data: where the marker, a state it names or the commit at `HEAD` cannot
  be read completely, `recover` undoes the change with the states that are left.
  A lost `HEAD` goes to the newest readable commit in `.git/logs/HEAD`, and what
  the lost commit brought is taken from the index. Where the state before is a
  substitute, files are renamed to `<name>.kept` instead of deleted or replaced.
  Profiles and settings in `BepInEx/config/` that are there stay as they are then.
  Emptied files in `.git/objects` are deleted first, because git would take them
  for the content and never write it again. A file whose
  recorded content is damaged stays as it is and is named. The player is told
  once, and with no readable commit left nothing is touched. `list_mods` and
  `status` take the lock for this when the history cannot be read or is empty.
- Lock files of a killed git process are deleted, and an index that differs from
  `HEAD` is reset.
- In a folder whose `.git` sptmod did not create, every operation that takes the
  lock refuses with a `GitError` and writes nothing, and `status` leaves the
  `.gitignore` alone.

Accepted limits:

- An identical file that an older version force-installed over another mod's file
  left no trace in the history. Removing the mod beneath still deletes it.
- A single trader folder missing from SPT's own database is not noticed, so the
  profile cleanup takes that trader for mod content if a mod ships its ID.

## Setup and the way back

Setup records a game folder exactly as it is and changes no existing file. That
state is the earliest one the player can return to.

### Setting a folder up

`init_game_dir` refuses with `GameRunningError` while the server or the game runs.
It then works in this order:

1. Look for an existing `.git`. A folder sptmod set up raises
   `AlreadyInitializedError` (`ALREADY_INITIALIZED`, 409), which the setup screen
   treats as done. A setup that was killed is completed. Any other `.git` is a
   `ConflictError`, and nothing in it is touched. A repository in a parent folder
   does not matter.
2. Record the state at setup: one commit without a parent that holds every file
   below the managed paths, also of mods nobody adopts. `refs/sptmod/introduction`
   keeps it. It is not part of the History.
3. Prepare the initial commit `chore: clean SPT <version>` with the trailer
   `Spt-Version`, which holds everything except the mods, and one commit per
   adopted mod. `HEAD` moves once, at the end.

A setup that fails removes the `.git` and the `.gitignore` it created. Only
`.sptmod-lock` may stay.

What cannot be recorded:

- A profile, a setting or a file of SPT that cannot be read refuses the setup and
  is named.
- A file or folder of a mod that cannot be read is noted by name in the trailer
  `Unreadable-Files`. The return never deletes anything at or below it.
- A file outside the mods whose name git cannot record is named in `warnings`.
- A managed folder that is a link, or that holds a `.git` of its own directly
  (the runtime folder, its `user` or `user/mods`, `BepInEx` and its subfolders,
  `dotnet` and `user/patchers` of SPT 5),
  refuses the setup and is named.

`InitResult` carries `pre_existing_mods` (the mods that can be managed), `adopted`
and `not_adopted` (path and reason). `not_adopted` names every mod that cannot be
managed, whatever `adopt` says; one odd mod never ends the setup.

### Adoption

`adopt_mod` takes a mod folder or a loose file below the server mods,
`BepInEx/plugins` or `BepInEx/patchers`. A prepatcher of SPT 5 that was put there by
hand is a mod of its own, named by its folder, like the client half of a server mod.
When an update of a mod ships files into that folder, the entry becomes part of the mod:
the same switch removes it first, and a warning names it and the files the new version replaced. That holds only for an active
entry without a Forge link that has nothing else and that no other mod was put over.
SPT's own client files are no mods. Name,
version and GUID come from `package.json`. What is missing there comes from the folder
or file name and the main DLL: what its plugin attribute declares goes before the version
resource, which is often a default. The version is `0.0.0` when nothing names one. Passed values win. A name that an installed or disabled mod
already has gets ` (client)` or ` (server)` appended, then a number. `Mod-Source`
is the path in the game folder.

Not manageable, each with its reason: a developer copy (a folder with a `.git` in
it), a link, a name git cannot record, and a mod with files that cannot be read.
Files that were recorded without an owner, because another mod was put over them,
can still be adopted later.

A mod that was there at setup and was not adopted does not block any operation. A mod
copied in by hand later does, until it is adopted or moved away. `status` lists both
under `manual_mods`.

### Going back to the state at setup

`restore_setup` makes every managed file what it was at setup: mods, settings,
profiles and SPT itself. `plan_restore_setup` reads only and answers whether that is
possible, the date of the setup, the mods that go (hand-copied ones by path), the
mods that come back or were changed since, the profiles that change or come back
(`profiles`) and the profiles that were not there at setup and go
(`profiles_removed`). A folder an older version set up has no recorded state; the
plan then gives that as the reason. The files new in SPT 5 stay as they are when an
sptmod that did not know them recorded the state at setup; when the programs of SPT
changed since, the return refuses instead of mixing two versions, until SPT is back at
the version of the setup. The same holds for server prepatchers that came with no
archive, without the refusal; the trailer `Server-Patchers` of the recorded state
(`Introduction.knows_spt5`) says that the setup looked for all of them.

The return never refuses because of files sptmod does not manage. It does refuse,
and the plan says so, while a recorded file that has changed cannot be read, because
that file could not be secured. Under the lock it
copies the profiles that change or go into the game's backups folder and then makes
one switch with these commits:

1. `snapshot: everything before going back to the state at setup`, with all changes
   there are now, hand-copied mods and hand-deleted files included.
2. One removal per mod that goes or is put back, which ends all its claims on files.
3. One adoption commit per mod that was adopted from files of the setup, with those
   files. Afterwards every mod can be disabled, enabled and removed as right after
   setup.
4. `setup: back to the state at setup`, with everything else.

Mods that were never adopted return as unmanaged files. The SPT version is resolved
again and stored. The result names everything left in place: developer copies, names
that cannot be recorded and unreadable files. A mod that could not be read at setup
and was adopted later comes back as it was when it was adopted, and the result says
that its state at setup is unknown. When nothing changed since the setup, nothing is
committed and a notice says so.

In a folder of SPT 5.0 the originals of the game files sptmod patched go back as
well, also when nothing else changed. That happens last: a return that fails before
leaves a game that starts, and one that is cut short is completed by the next one.
What cannot be put back, because no original is kept, is named in the notice and
does not fail the return. The launch lock is held throughout, so a return during a
launch is refused (`LAUNCH_FAILED`), and a launch during a return as well. The plan
does not mention the game files.

Accepted limits: the return does not recreate empty folders, and a file it has to
recreate gets the system's default permission bits.

## Dirty-tree UX (deviates from a literal reading of HANDOFF §4b)

Before any mod operation: game-running check, then — if the tree is dirty —
changed profiles/configs are secured in an AUTOMATIC snapshot commit and the
operation proceeds (that state is the normal aftermath of playing). Two more
kinds of tracked change are secured the same way instead of blocking, each
with its own `StatusReport` field and its own snapshot subject:
`modified_mod_settings` (changed or deleted tracked files below an ACTIVE
mod's directory — the mod rewrote its own config while the game ran) becomes
`snapshot: mod settings changed`, and `game_files_changed` (changed or
deleted tracked files no mod commit accounts for, e.g. `BepInEx/plugins/spt/`
after an SPT update) becomes `snapshot: game files updated`, after which the
SPT version is resolved again and stored in `sptmod.sptversion`. What is left
in `other_modified` — a tampered tracked file no active mod owns, such as a
loose plugin DLL — and mods copied in by hand since the setup still block, with a
plain-language message suggesting adopt. Mods that were there at setup and were not
adopted do not block. `ensure_installable` in services/state.py.
The explicit `snapshot` service (`sptmod snapshot`, RPC `snapshot`, the
Profiles-tab button) secures the same two classes first, through the shared
`secure_updated_files`, and only then commits the profiles and configs, so
an SPT update the user snapshots is committed instead of being left behind.
`SnapshotResult` reports the three classes separately: `game_files`,
`mod_settings` and `commit`/`files`, the latter empty when no profile or
config changed. Only a call that commits nothing at all raises.
Untracked files an active mod writes inside its own directory (settings a mod
generates while playing) are runtime data: `status` leaves them out of the
report, so they never block and an active mod's are never snapshotted. `remove`
and `disable` take them out together with the mod, because a leftover file would
otherwise keep the directory alive and resurface as a foreign manual install, and
keep them for when the mod comes back (see "Who owns a file").

## Profile residues and cleanup

After a mod is removed or updated, its content may still be referenced in the
player profiles — installed items, accepted quests, trader standing. The
residue detection (§7 of HANDOFF, `check_profiles` service) identifies this
content so the user can remove it before gameplay resumes. This section
documents the structured categories, the two-phase cleanup service, and the
backup / snapshot protocol.

### Residue categories and collection

The category table below names 16 structured residue kinds and one report-only
fallback. Each category specifies the JSON path(s) where the content lives, the
character scope (``pmc``, ``scav``, or shared sections), and the cleanup action.
IDs are collected from the db files the mod owns, or owned last when it is
disabled or removed, however many updates brought them: items (24-character
hex object keys and `_id` entries), traders (directory names below `db/traders/`
and the `_id` of `base.json`), quests (`_id` entries below a `quests` path
segment), recipes (`_id` entries below a `hideout` path segment, plus entries of
`recipes`, `scavRecipes`, `cultistRecipes` dicts), and achievements (`id` entries
in `achievements.json` or files below `achievement`/`achievements` segments).
Quests, recipes and achievements stored as `{id: {...}}` count by their key.

**SPT's own IDs are no mod content.** A mod that overrides a vanilla item, trader
or quest ships SPT's ID. `core/profile/vanilla.py` reads every 24-character hex
ID from `templates/`, `traders/`, `hideout/` and `globals.json` below
`<runtime>/SPT_Data/database/` plus the folder names below `traders/`, and they
are taken out of the mod's IDs for the cleanup, its plan, the residue check and
`check_profiles`. The database counts as readable only when
`templates/items.json`, `templates/quests.json`, `templates/achievements.json`
and `hideout/production.json` parse and hold at least one ID, at least one trader
has a `base.json` that parses, and `globals.json` is not damaged; it may be missing,
because it holds no ID a cleanup looks for. Otherwise the
plan, the cleanup and `remove_mod(clean_profiles=True)` refuse with
`NotAGameDirError` and change nothing, while the checks without a cleanup work
with the unfiltered IDs. The database is read only for a mod that has any content
ID.

**The `_tpl` correction:** An early bug read `item.get("tpl")` instead of
`item.get("_tpl")`, so inventory residues were detected only by the string
fallback. The inventory template field in the real profile is `_tpl` (verified
against SPT 4.1.3 live profiles and the server DLL); this fix ensures hits are
found structurally and attributed to the correct profile location.

| Category | Characters | JSON path | Matched against | Action |
|---|---|---|---|---|
| `item` | pmc, scav | `/characters/<c>/Inventory/items` | `items[]._tpl` ∈ ids | remove item and its descendants |
| `encyclopedia` | pmc, scav | `/characters/<c>/Encyclopedia` | dict key ∈ ids | remove key |
| `wishlist` | pmc, scav | `/characters/<c>/WishList` | dict key ∈ ids | remove key |
| `trader` | pmc, scav | `/characters/<c>/TradersInfo` | dict key ∈ traders | remove key |
| `trader-purchase` | — | `/traderPurchases` | dict key ∈ traders | remove key |
| `quest` | pmc, scav | `/characters/<c>/Quests` | `[].qid` ∈ quests | remove entry |
| `repeatable-quest` | pmc | `/characters/<c>/RepeatableQuests` | entry's `_id`/`templateId`/`questStatus.qid` ∈ quests or `traderId` ∈ traders | remove entry |
| `task-counter` | pmc, scav | `/characters/<c>/TaskConditionCounters` | key/value `sourceId` ∈ quests | remove key |
| `hideout-production` | pmc, scav | `/characters/<c>/Hideout/Production` | key/value `recipeId` ∈ recipes | remove key |
| `hideout-area` | pmc, scav | `/characters/<c>/Hideout/Areas` | any `_tpl` ∈ items anywhere below `Areas[].slots[]` | reset slot to `{"locationIndex": n}` |
| `unlocked-recipe` | pmc, scav | `/characters/<c>/UnlockedInfo/unlockedProductionRecipe` | list element ∈ recipes | remove element |
| `insured-item` | pmc, scav | `/characters/<c>/InsuredItems` | `tid` ∈ traders or `itemId` in inventory closure | remove entry |
| `achievement` | pmc | `/characters/<c>/Achievements` | dict key ∈ achievements | remove key |
| `insurance` | — | `/insurance` | entry `traderId` ∈ traders → whole entry; else entry `items[]._tpl` ∈ items → those items + descendants | remove entry or items |
| `dialogue` | — | `/dialogues` | dict key ∈ traders → whole dialogue; else message `templateId` starts with quest id or message `items` hold a matching `_tpl` | remove dialogue or message |
| `userbuild` | — | `/userbuilds` | any `_tpl` ∈ items inside `weaponBuilds`/`equipmentBuilds`/`magazineBuilds` | remove the whole build |
| `string` | — | — | raw-text hit of an id no category attributed | report only, never edited |

Residues are emitted character-major (``pmc``, then ``scav``, then shared
sections) and category-minor in the order above; ``string`` is always last.
``hideout-production``, ``hideout-area``, ``insured-item``, and ``userbuild``
were never observed populated locally; the rules only depend on verified key
names and degrade to "no hit" when a container is missing or of an unexpected
type. ``hideout-area`` deliberately rebuilds the slot from its `locationIndex`
to avoid losing unknown payload data.

### Two-phase cleanup service

`plan_profile_cleanup(path, mod_name)` reads only and reports what a cleanup
would remove; `clean_profile(path, mod_name, profiles=None)` applies it. The
plan is built by the exact code that does the cleaning — a single private
function `clean_document(profile, ids)` produces both the cleaned document and
the report — so the preview never disagrees with the real run.

### Write sequence and backup protocol

When a profile changes, it is backed up to `<runtime>/user/profiles/backups/
<YYYY-MM-DD_HH-MM-SS>/<profileId>.json` (SPT's own convention, UTC timestamp),
then all changed profiles are written as one switch (see "File ownership and the
switch"): either every profile is cleaned or none, and the backup copies of a
cleanup that failed are deleted again. Serialization uses
`json.dumps(data, ensure_ascii=False, separators=(",", ":"))` with no indentation
or trailing newline, byte-identical to SPT's own format when the profile is
unchanged.

After any profile changes, a snapshot commit is created with the message
`snapshot: cleaned profiles for <mod>` and **no Mod trailers**. A `Mod:` trailer
would make the profile commit look like a mod's own commit, so `current_mods` (services/common.py)
would take it as the mod's head and lose the state the mod is in.

### `remove_mod(clean_profiles=True)` ordering

When removing a mod with profile cleanup enabled:
1. Ensure the game is closed and the tree is installable (auto-snapshot dirty
   profiles/configs if needed).
2. Work out the removal. A file another mod was written over refuses here, before
   any profile is touched.
3. Work out the cleaned profiles and back up the ones that change.
4. Switch once: the profile snapshot and the removal are two commits of one
   change, so either both happen or neither. The runtime data is kept in a step
   between them.

The residue check is skipped: what survives a cleanup is what no cleanup can
attribute (the ``string`` category), and blocking the removal on it would defeat
the purpose. Unattributed ids travel out in `RemoveResult.cleanup.untouched`.

### Deliberately untouched

`Inventory.favoriteItems` and `Inventory.fastPanel` dangling references when
their items are removed are repaired if the items belong to the mod (the items
are deleted, so the references become invalid). Other dangling references stay
in place: `Hideout.Improvements`, customization unlocks, skills, stats, RagFair
info, notes, bonuses, friends, `btrDelivery`, and `spt.mods` are not cleaned
because their ids (improvement ids, customization suite ids, skill names, mod
names) are not collected from the mod db and so a structured claim would be
guesswork. The ``string`` category reports them; they may be removed manually
if needed. No restore service exists — a user can undo a cleanup via git History
by manually reverting the snapshot commit, and the SPT-side backup copy remains
recoverable as long as the server hasn't rotated it past its `maxBackups` limit
(default 15 runs).

## Parallel operations (the apply lock)

Each RPC call is its own process, so several operations can run at once.
Downloads land in a persistent cache (reused across runs), extraction unpacks
into a staging directory below the user cache dir (swept after a day). Only the
final apply step — recovery of an interrupted change, conflict check, switch,
commit — holds an exclusive lock (`.sptmod-lock` in the game directory, ignored
by the whitelist gitignore).
The file is created once and then stays; exclusivity is an operating-system
lock on it (`fcntl.flock`, `msvcrt.locking` on Windows), which the system
releases when the holding process ends, so a crash leaves nothing behind that
blocks — a lock file nobody holds is simply taken, and what that process left
half done is undone before the new holder starts. Its JSON content only names
the running operation for the waiter's message. A colliding apply waits (up to
five minutes, reporting that operation through the progress callback) before
raising `OperationInProgressError` (`OPERATION_IN_PROGRESS`); read-only calls
never lock. `ensure_installable` runs inside the lock; its pre-download run
is skipped while another apply holds the lock, because that apply's
not-yet-committed files would look like manual installs.

## Download cache

A persistent cache for downloaded mod archives lives sibling to the staging
directory under `user_cache_path("sptmod")/downloads`. Each archive is keyed by
its Forge `version_id` (globally unique object id), followed by `-<build id>` when
the link ends in one, which it does for a version with several builds
(`download_key`): two installations on different SPT versions share this cache,
and the size does not tell two builds apart when it is equal or unknown. The
rest of the `link` is a redirecting CDN URL and not identity. On-disk layout: `<id>/meta.json` +
`<id>/<archive name>` for complete files, `<id>.part` + `<id>.part.json` for
unclaimed partials, `<id>.<token>.part` for one claimed by a process.

A cache hit skips HTTP and reports "Using the downloaded file". Resume via
`Range` header with 206 response (or 200/mismatch restarts from zero). Integrity
is size-only because the Forge exposes `content_length` (nullable) and no hash;
a mismatching cached file is deleted and fetched once more; a mismatching fresh
download raises `ArchiveError` and is discarded, so the next attempt fetches the
whole file instead of continuing a wrong one. A cached archive an install,
an update or an SPT change cannot unpack, or that holds no complete SPT, is
removed for the same reason; a missing unpacking tool keeps it.

Concurrency: no lock spanning the download — claim by atomic rename of the
`.part`, unique work files, `os.replace` publish; a second finisher overwrites
an identical payload. Cache I/O failures degrade to "no entry" and never surface.

LRU by directory mtime (touched on reuse), default 20 GiB capacity, sweep
after each completed download. Partials older than 7 days are swept. The archive
keeps its real name so extraction messages stay readable.

Implementation: `core/forge/cache.py` and `core/forge/download.py`. `_install_plan` (services/install_forge.py)
temp dir is gone (`install_from_archive` creates its own); `update_mod` keeps its
temp dir for extraction. `clear_catalog_cache` with `downloads: true` wipes the
download cache.

## Archive handling (hardened by a 21-real-mod corpus)

- Anchor search: trusted server prefixes are the exact segments `spt` and
  `spt_runtime` before `user/mods` (NOT `startswith("spt")` — junk like
  `spticons/user/mods` must not anchor). Bare `user/mods` or `plugins`
  anchors need corroborating content (package.json child / a DLL). Real
  server mods often ship WITHOUT package.json — metadata then falls back to
  `--name`/`--version` overrides or the plan entry's version.
- `BepInEx/patchers/` is a recognized client anchor besides `plugins/`.
- `user/patchers` with a trusted prefix, or next to an accepted bare `user/mods`, is a
  server anchor for a folder of SPT 5
  only (`find_anchor(has_server_patchers=)`). For SPT 4 it is passed over: the
  rest of the archive is installed, and one with nothing else is refused.
- Files outside every anchor, such as a program in the archive root, are not
  installed and not mentioned.
- A hybrid archive must anchor both halves or fail — never silently install
  the client half only.
- Files below `BepInEx/config` are no mod files; `ArchiveLayout.settings` lists them
  for the warning of the install.
- Canonical internal targets are `SPT/user/mods` and `SPT/user/patchers`; services translate them to the
  detected runtime dir on copy (`for_game_layout` in services/common.py).
- Extraction: traversal-validated member names for all formats; encrypted
  archives raise typed `ArchiveError`; rar via rarfile with the bsdtar
  backend (rar CREATION is impossible in tests — real samples live in
  `tests/data/`).
- Multi-DLL client name heuristic prefers the DLL whose stem matches the
  archive filename stem.

## Forge integration (docs/FORGE_API.md is authoritative)

- Canonical host `https://sp-mod.com/api/v0` (the Forge MOVED there;
  forge.sp-tarkov.com is defunct). `SPTMOD_FORGE_URL` env var overrides,
  explicit `base_url` beats the env var. **No authentication exists** — the
  v0 API is public read-only; every HANDOFF mention of login/tokens/keyring
  is obsolete.
- Client: token-bucket throttle (default 200/min vs the server's 300/min),
  429 backoff honoring Retry-After, guarded pagination (repeat-URL set +
  `current_page >= last_page`), envelope/error mapping, streaming with
  `follow_redirects=True` (download links 307-redirect to CDNs/GitHub).
- Catalog cache: SQLite in the platformdirs config dir (never the game dir); the
  default db path lives in `core/forge/catalog/schema.py`, so tests patch
  `XDG_CONFIG_HOME` rather than platformdirs.
  Schema evolution = `MOD_COLUMN_MIGRATIONS` (mods) + `VERSION_COLUMN_MIGRATIONS`
  (versions) ALTER lists applied on open; the cache is disposable. Cached per
  mod: thumbnail, teaser, favourites, endorsements, category title, license
  name+link, source links (JSON column), featured/ads/AI flags, the reduced
  description plus the `updated_at` it was fetched for, and `first_seen_at`
  (UTC ISO-8601 Z, stamped on first insert, preserved across upserts, NULL for
  pre-column rows = never "new"). Per version: `fika_compatibility` (nullable;
  `compatible|incompatible|unknown`), filled only by `fetch_versions` (include=versions
  summaries carry none; `_merge_version` preserves stored values). Delta sync
  via `filter[updated_between]` (one-day overlap, idempotent upserts); a FULL
  sync prunes rows the API no longer returns — but never on an empty response.
  `DATA_VERSION` is "3": the first sync after the builds were added runs full. Unicode-correct casefold search;
  `%`/`_` literal. Both `CatalogMod` and `CatalogVersion` schemas expose all fields.
- `browse_catalog` judges the entries against the SPT version of the game
  directory unless a caller passes `spt_version=`, which lets the UI ask what
  is ready for a release the player has not installed yet.
- Builds: a version can have one file per SPT range (`CatalogVersion.builds`, a JSON column; NULL = the Forge has
  not said). `rows.supports` judges compatibility by the builds and falls back to the version's own constraint, and
  `rows.download_of` picks the link. A version with several builds carries a joined constraint
  (`~5.0.0 || ~4.1.2`) that `version_matches` does not read, so before builds were known such a version fitted no SPT
  at all. Its own link is the build for the newest SPT and is never used. `plan_install` asks the Forge for the
  versions of the target again while the builds of any of them are unknown. Every plan entry, dependencies
  included, has its versions fetched before its download is chosen, because the version's own link moves to a new
  build as soon as there is one; the link of the dependency answer counts only for a version the Forge does not
  list. `merge_version` keeps known builds when an
  answer has none and drops a stored link when the builds changed. `/mods/updates` names the right build itself.
- Compatibility filter: an EMPTY `spt_version_constraint` counts as
  INCOMPATIBLE (old hub imports would otherwise flood the filter — 749 false
  positives measured). Install-time §6 checks stay tolerant (warning).
- `resolve.plan_install`: `/mods/dependencies` per-pair value IS the direct
  dependency-node list (`[]` = none; an OMITTED pair = unresolvable target).
  Dependencies-first ordering, diamond dedup, cycle detection, fail-closed
  `_is_satisfied` on unparseable versions. Every plan entry gets its
  link via `catalog.fetch_versions` (see "Builds").
- `install_mod`: one commit per plan entry with `Mod-Forge-Id`,
  `Mod-Forge-Version-Id`, `Mod-Source`=URL; `Mod-Version` falls back to the
  plan entry's version for metadata-less archives (check_updates needs valid
  `id:version` pairs). Mid-plan failure raises `PartialInstallError`
  (`PARTIAL_INSTALL`, 409, `details.installed`). The plan is re-resolved at
  execution (documented TOCTOU acceptance).
- `update_mod`: ONE commit that replaces every file the mod owns, whichever of
  its versions brought it, subject `mod: NAME OLD → NEW`, `Mod-Previous-Version`,
  `BepInEx/config/` untouched, edited settings kept (see "File ownership and the
  switch"). The clean-tree guard runs before the Forge query. The mod is looked up
  again under the lock, so one that was disabled or removed during the download
  raises `ModNotFoundError` and stays that way.
- `get_mod_details`: cached mod + versions + description (HTML stripped to
  text server-side — never render Forge HTML). The description is served from
  the cache while its stored stamp equals the mod row's `updated_at`, so a
  restart costs no request; a sync that moved the mod on triggers exactly one
  refetch. Degrades to the stored (or empty) description when the Forge is
  down.
- `browse_catalog` also answers with the installed mods no cached mod stands
  for. `Catalog.classify` walks the cached rows, so a mod a player built
  themselves or adopted by hand produced no entry at all and was invisible in
  the desktop app while `sptmod list` showed it. The service layer
  (`_local_entries` in `services/catalog.py`) adds one entry per installed mod
  that no cached row stands for, by Forge ID or by casefolded name. A row linked
  to one mod by its Forge ID never stands for another of the same name, which gets
  an entry of its own; the catalog
  stays repository-independent and its "one entry per cached mod" contract
  holds. Both receive the active AND disabled mods (never the removed ones; a
  disabled mod keeps its cached row `available`), so turning such a mod off does not
  make the row -- and with it the way to turn it back on -- disappear. The
  entry carries the installed version, no `latest_version`, an empty
  `detail_url`, and `local=True` (an additive field of `CatalogEntry`). Its
  `mod.id` is derived from the casefolded mod name through a truncated
  blake2b digest and made negative, so it is stable across calls (the frontend
  keys its rows by it), can never collide with a Forge ID, and two names
  landing on the same number walk down until one is free. `search_catalog`
  keeps reporting cached rows only. `check_updates` ignores these mods for the
  reason it always did: they carry no Forge ID.
- Catalog-unavailable (unwritable config dir etc.) is a typed
  `CatalogUnavailableError` (`CATALOG_UNAVAILABLE`, 503); export degrades to
  a linkless list instead of failing.
- `list_favorites` and `set_favorite(mod_id, favorite)`: Forge mod ids marked as
  favorites, stored in `favorites.json` in the platformdirs config dir (same
  location as the catalog SQLite db), outside every game directory. The file is
  NOT part of the disposable cache — it survives `clear_catalog_cache` and
  applies across all game folders. Marking is independent of the catalog: any
  Forge id is accepted and duplicate marks are idempotent. Returns the full id
  list. Frontend joins the favorites set with browse results by id, so a
  favorited-but-uncached mod displays as a favorite without a catalog entry.

## Forge links

A mod gets updates only with a Forge id. One that was adopted or installed from an
archive has none, so sptmod suggests which Forge mod it looks like and the player
confirms, picks another one or declines. Nothing is ever linked without that answer,
because a mod of the same name can be the player's own fork (`services/links.py`).

**Finding candidates** (`core/forge/matching.py`). The strongest thing both sides know
is the mod's GUID: the Forge demands it since SPT 4.0 and expects the one in the mod's
own files. `core/assembly.py` reads it from the DLL as plain bytes, without running or
loading anything:

- A client plugin carries it in the `[BepInPlugin]` attribute, with name and version.
- A server mod stores or returns it as a string literal. The GUIDs of its dependencies
  are used differently in the code and are not taken for its own. Literals count only
  when no DLL of the mod is a plugin.

Only without a match by GUID does the name count: name, slug, or author and name are
compared as letters and digits. A suggestion is `clear`, and then preselected and part
of "link all", only with exactly one candidate that has the only GUID the mod's files
name, or exactly the same name, no contradicting GUID or author, and no other mod competing for it. Names that
differ only in casing are never clear, nor is a disabled mod found by name. Mods built in a project folder of the player are
not suggested, but can be linked by hand. Without a catalog `suggest_links` answers with
a `notice` instead of an error.

**The record.** An answer is one commit without file changes. It carries the mod's full
trailers with the state it has (`enabled` or `disabled`) and `Mod-Link`:

- `confirmed` comes with `Mod-Forge-Id`, and with `Mod-Forge-Version-Id` when the
  catalog knows the installed version.
- `declined` comes with both empty. It stands for a declined suggestion and for a
  removed link. Suggestions for a mod of that name stay away until it is linked by hand.

`mods_in` takes the Forge ids from such a commit, but never state, date or files of the
mod. Older versions of sptmod read it as a mod with that id. Folders from before have no
such commit, so their mods simply have no link yet. Going back to the state at setup
changes files and keeps the answer given for the same adopted mod.

**Versions the Forge never published.** `/mods/updates` leaves out a mod whose version it
does not know under exactly that name, such as `6.0.2.0` or `0.0.0`. `check_updates` then
asks once more with the closest version in the catalog cache.

**Two halves.** Many mods consist of a server folder and a client plugin, which are
adopted as two mods. Both can be linked to the same Forge mod, which no other pair can.
An update replaces both in one switch with one commit each: the server half gets what is
below the server mods folder, the client half the rest. A disabled half stays as it is.
A half without the link is a foreign mod, so its files block the update. The older active
half stands for the catalog row, so the row shows an update as long as one is behind.

**Mods without a link stay as they are.** They satisfy a dependency with their name or GUID
in any version. Neither an update nor a dependency replaces their files, also not with
`force`, or takes the place of a disabled one that could be enabled. Only installing a mod
by name or from an archive with `force` can.

## Mod thumbnails

The Forge image host `files.sp-mod.com` sits behind Cloudflare hotlink
protection: it answers 403 unless the request carries
`Referer: https://sp-mod.com/`. A webview `<img>` element can never send that
header, so every thumbnail failed. It is hotlink protection, not a CSP
restriction. The images are therefore fetched in Python, where the header can be
set, and handed to the frontend as base64 `data:` URLs.

`core/forge/thumbnails.py` fetches through `ForgeClient.stream` with the Referer
derived from the configured Forge base URL, so an `SPTMOD_FORGE_URL` override
keeps working and no fourth httpx site appears.

Cache: `workspace.thumbnail_cache_dir()` = `<user cache>/sptmod/thumbnails`,
sibling to the download cache. Layout `<key>` for the bytes, `<key>.json` for
`{"url", "media_type"}`, `<key>.part` while writing; the key is the sha256 of the
image URL and the sidecar stores that URL, so a mod whose thumbnail moved misses
instead of being served a stale image. Per-image cap `MAX_IMAGE_BYTES` 4 MiB,
cache cap `MAX_CACHE_BYTES` 128 MiB, LRU by mtime swept after a write.
Disposable like the download cache: every read, write or clean-up failure
degrades to "no thumbnail" rather than failing the view. `clear_catalog_cache`
wipes it too, with no new request or result field.

`get_thumbnails(mod_ids, *, db_path=None, cache_dir=None) -> dict[int, str | None]`
in `services/catalog.py` takes the image URL from the catalog row only, so a
caller can never make the app fetch an arbitrary URL. RPC route
`get_thumbnails`, request `{mod_ids, db_path?, cache_dir?}`, response
`{thumbnails: {"<modId>": "data:…" | null}}` — JSON object keys are strings on
the wire.

Frontend `src/lib/thumbnails.ts`: `loadThumbnail(modId)` over a module-level
session cache (mod id -> data URL or null), per-id in-flight de-duplication and
microtask coalescing into one rpc call, sequential batches of 32, in-memory LRU
of 256 entries. It imports only `api/client.ts`, so `api/transport.ts` stays the
app's only invoke/listen site. A failed batch resolves every id in it to null
and is remembered for the session, so a transient failure shows placeholders
instead of retry storms.

`ModRow` loads the data URL in a `$effect` and renders it in the list row and in
the detail dialog. The letter placeholder of the list row covers "no thumbnail",
"still loading" and "failed" alike, so nothing shows a broken-image icon or
raises a toast; the detail dialog carries no placeholder and renders the image
only once it is loaded.

## Mod sets

A mod set is a named list of mods with the state each of them should have. A
player profile can be bound to one set; launching that profile makes the
installation match the set first. Applying a set is AUTHORITATIVE: mods the set
turns off and active mods the set does not name at all are turned off, so what
runs afterwards is exactly the line-up the set describes. A set never installs,
updates or downgrades anything.

**Storage.** `platformdirs.user_config_path("sptmod", appauthor=False) /
"modsets.json"` (`core/modsets.py`), one document for the user, its top level
keyed by `str(game_dir.resolve())`. Deliberately NOT a file in the game
repository: it would need whitelist changes, would surface in the
`game_files_changed` bucket with its SPT-version side effect, and would compete
with git as the source of truth about the installation. Keying by resolved game
directory keeps the sets of several game folders side by side. Every service
function takes a keyword-only `store_path` seam (tests never touch the real
file). Writes rewrite the whole document (`save_sets`), so the entries of other
game directories survive, through mkstemp + `os.replace` — a crash mid-write
leaves the previous document intact, and the abandoned `.modsets-…` temp file
is never read. Unlike `favorites.py`, an unreadable or malformed store raises
`InvalidMetadataError` naming the file instead of reading as empty: a set
decides which mods a player runs, and silently losing sets is worse than a loud
failure. Unknown keys of a well-formed document are ignored.

On-disk shape:

```json
{"version": 1, "games": {"/home/user/Games/SPT": {
  "sets": [{"name": "Fika night", "created_at": "2026-09-08T18:04:11Z",
            "entries": [{"forge_id": "1234", "name": "SAIN", "version": "3.2.1", "enabled": true},
                        {"forge_id": "", "name": "MyLocalMod", "version": "1.0", "enabled": false}]}],
  "bindings": {"6712a9f0c1d2e3f4a5b6c7d8": "Fika night"}}}}
```

An entry's `name` is the install-commit `Mod:` trailer name, `forge_id` is empty
for mods the Forge knows nothing about, `created_at` is UTC ISO-8601 Z.

**Names.** Compared with `casefold()`, stored with the casing the user typed,
surrounding whitespace stripped; a name that is empty afterwards raises
`InvalidMetadataError`. Saving over an existing set keeps its `created_at`.

**Interchange and share code.** `export_mod_set` renders a set as JSON with
indent 2 and a trailing newline, wrapped under `"mod_set"` (never confused with
`export_mods`' `{"mods": [...]}`); only `name` and `entries` travel, the
importing installation stamps its own `created_at`. The same content is also
returned as a share code: `SPTMODSET1-` + urlsafe base64 of `zlib.compress(...,
9)`, `=` padding stripped. Decoding re-pads with `"=" * (-len(body) % 4)` and
unpacks at most 4 MiB, so a short code cannot claim a large amount of memory;
more content than that, or a damaged code, is an `InvalidMetadataError`.
`import_mod_set` dispatches on the stripped text — `SPTMODSET1-` = code, `{` =
JSON file content, anything else is refused — so file names carry no meaning. A
file that is not UTF-8 is an `InvalidMetadataError` as well.

**Service functions** (`services/modsets.py`, all with keyword-only
`store_path`; `InvalidMetadataError` for an unreadable store is possible in
every one of them and left out of the table):

| Function | Purpose | Errors |
|---|---|---|
| `list_mod_sets(path)` | every stored set plus every profile binding | — |
| `save_mod_set(path, name, entries=None)` | store a set, replacing one of that name | `InvalidMetadataError` (empty name), `GitError` |
| `delete_mod_set(path, name)` | remove the set and unbind the profiles pointing at it | `ModSetNotFoundError` |
| `rename_mod_set(path, name, new_name)` | rename, retargeting the bindings | `ModSetNotFoundError`, `ModSetExistsError` |
| `export_mod_set(path, name)` | file content and share code of the set | `ModSetNotFoundError` |
| `import_mod_set(path, set_file=None, content=None, name=None)` | store a set from a file or a code | `InvalidMetadataError`, `ModSetExistsError` |
| `bind_profile_set(path, profile_id, set_name=None)` | play a profile with a set, or unbind it | `ModSetNotFoundError` |
| `plan_mod_set(path, name)` | read-only report of what applying would change | `ModSetNotFoundError`, `GitError` |
| `apply_mod_set(path, name, ignore_missing=False, progress=None)` | make the mods match the set | `ModSetNotFoundError`, `ModSetIncompleteError`, every error a mod change raises |

Without `entries`, `save_mod_set` captures the installation as it is now: every
mod except the removed ones, `enabled` = currently active, sorted by casefolded
name. That is both "save the mods that are on now" and "save an edited set".
Renaming a set to another spelling of its own name is allowed. `import_mod_set`
takes exactly one of `set_file` and `content` and stores the set under `name`
when the exported name is taken; `bind_profile_set` without `set_name` unbinds,
and does not validate the profile id. There is no separate "get the binding of a
profile" function — the bindings come with `list_mod_sets`. The feature has no
CLI commands; it is reached through RPC and the desktop app.

**Plan matching.** Against the active and disabled mods, linked by non-empty
`forge_id` first, then by the exact name, then by the casefolded one unless
another entry names that mod exactly:

| Set entry | Installation | Plan |
|---|---|---|
| on | active | `unchanged`, plus `different` when the set names another version |
| on | disabled | `enable` |
| on | removed or not installed | `missing` |
| off | active | `disable`, reason "the set turns this mod off" |
| off | anything else | `unchanged` |
| not named | active installed mod | `disable`, reason "the set does not include this mod" |

`different` is report-only. The mods no entry names are appended to `disable`
sorted by casefolded name.

**Applying.** `apply_mod_set` raises `ModSetIncompleteError(name, missing)`
before touching anything when the plan has missing mods and `ignore_missing` is
not set; with the flag the rest of the set is applied and the missing names are
reported in the result. It takes NO lock of its own: it calls the public
`disable_mod` / `enable_mod`, each of which takes the apply lock and runs
`ensure_installable` for itself. Nesting `game_lock` would self-deadlock, since
each call opens the file freshly and `flock` is per open file description. All
disables run before all enables. A mod that reported a no-op instead of changing
contributes its `ToggleResult.notice` to `notices` and does not appear in
`enabled`/`disabled`. `kept_files` names what left with the mods turned off and is not back, `notices` also what the mods turned on could not bring back. Errors (`ConflictError`, `DirtyTreeError`,
`GameRunningError`, `OperationInProgressError`, `GitError`) propagate at once —
the changes made up to that point stay applied. Progress: `plan` at 0 "Working
out what to change", then per change `int(100 * done / total)` with
`Turning off <mod>` / `Turning on <mod>`, then `done` at 100 "The mod set is
applied"; a set with nothing to change reports only `plan` and `done`.

**Errors and RPC codes:** `ModSetNotFoundError` (`MOD_SET_NOT_FOUND`),
`ModSetExistsError` (`MOD_SET_EXISTS`), `ModSetIncompleteError`
(`MOD_SET_INCOMPLETE`, `details.name` and `details.missing`, the latter an
additive `list[str]` field of `schemas.ErrorDetails`). Unreadable stores,
unusable import sources and empty names reuse `InvalidMetadataError`.
`SaveModSetRequest.service_kwargs()` overrides the `CoreModel` hook to hand the
service its core `ModSetEntry` objects instead of the schema mirrors.

**Frontend.** `src/lib/modsets.ts` holds the pure logic (entry rows with their
`on|off|missing|version` status, forge-id-first matching, set options, plan
summary, export file name sanitising, `missingFromError`, install targets that
resolve a missing mod's Forge id from the bound set so the install call uses the
id rather than the trailer name). `ModSetEditor` sits in every readable profile
panel of the Profiles page: a native select of the sets plus "No set", the entry
table with checkboxes and status badges, "Save" and "Save the installed mods as
this set", and the line "Starting this profile: …" from `plan_mod_set`. The
Mods view has a "Save current mods as set" button with a name prompt; a name
that already exists is confirmed before the set is replaced. The Settings page
has a "Mod sets" section listing the sets with Rename / Export (native save
dialog) / Copy share code (clipboard) / Delete, and an "Add a set" block taking
a picked file path or a pasted code — a pasted code wins over the file path, and
`MOD_SET_EXISTS` asks for another name. `ModSetDialog` is the "Mods are missing"
dialog with "Install the missing mods" and "Play without them".

## Local mod sources

A local mod source is a project folder a player builds mods in -- their own
forks, or mods that were never published. The folder is registered once and
**offers** every mod its `build` folder holds; installing takes one of those
mods and puts its newest build into the game directory. sptmod never runs a
build and has no second install path for these mods.

**Storage.** `platformdirs.user_config_path("sptmod", appauthor=False) /
"localsources.json"` (`core/localsources.py`), one document for the user, not
keyed by game directory: the same fork is installed into whichever installation
is played. Deliberately NOT a file in the game repository, for the same reasons
as the mod sets: it would need whitelist changes, would surface in the
`game_files_changed` bucket, and would compete with git as the source of truth
about the installation. Every service function takes a keyword-only
`store_path` seam (tests never touch the real file). Writes go through mkstemp +
`os.replace`, so a crash mid-write leaves the previous document intact. An
unreadable or malformed store raises `InvalidMetadataError` naming the file
rather than reading as empty -- silently forgetting the folders a player
registered is data loss. Unknown keys of a well-formed document are ignored.

On-disk shape -- the folder and when it was registered, nothing else:

```json
{"version": 1, "sources": [{"folder": "/home/user/projects/SPT-Dynamic-Goons",
                            "added_at": "2026-09-11T12:00:00Z"}]}
```

A source is identified by `str(folder.resolve())`, so registering the same
folder twice changes nothing. What a folder offers is never stored: it is read
from the archives on disk whenever it is asked for, so the registry cannot fall
out of step with the builds. Adding a folder that does not exist, or is no
folder, is an `InvalidPathError`.

**What a folder offers.** Every file DIRECTLY inside `<folder>/build` whose
suffix is in `archive.SUPPORTED_SUFFIXES` (`.7z`, `.zip`, `.rar`) is read the
way an install reads it -- `extract` into a staging directory, `find_anchor`,
`read_meta` from `services/install_archive.py` -- and offered under the mod name
and version the archive itself declares. That is the same source the install
commit's `Mod:` trailer comes from, which is why listing can link an offered mod
to the installed one without storing anything. **Sameness is that declared mod
name, compared casefolded**: two archives declaring the same name are two builds
of one mod and the most recently modified of them is the one offered; two
archives declaring different names are two mods, both offered. The search is
not recursive, so what a folder offers stays predictable no matter what a build
tool leaves in subfolders, and an archive that is no readable mod (a source
bundle, an archive that names no mod) is simply not offered instead of failing
the listing. A folder that offers nothing is the normal "nothing built yet"
state; only installing fails. The cost of reading the truth from disk is that a
listing extracts every archive of every registered folder.

The rejected alternative was the file-name heuristic: group the archives by
their stem with the trailing version stripped, so that `MyMod-1.0.0.zip` and
`MyMod-1.1.0.zip` read as two builds of one mod. It is cheap -- no extraction at
all, a listing costs one `readdir` instead of one extraction per archive -- and
it was rejected anyway, because a build tool's file naming is a convention and
not a contract. A renamed output file, a stem carrying a build number or a git
hash, or two unrelated mods whose file names happen to share a stem would each
silently split one mod into two offers or fuse two mods into one, and the offer
would then stand under a name the install commit contradicts. The declared name
is the same source that commit's `Mod:` trailer comes from, which is exactly
what lets a listing pair an offered build with the installed mod while storing
nothing; a heuristic that can disagree with the trailer buys its speed by
giving that up.

**No Forge linkage.** Nothing guesses a Forge identity from a mod name any
more: `install_from_archive` writes only the IDs a caller hands it, and the
Forge install path (`install_mod`) is the only caller that has any. A build
installed from a local source therefore carries empty `Mod-Forge-Id` and
`Mod-Forge-Version-Id` trailers even when the cached catalog holds a mod of
exactly that name and version. This is the property the feature stands on: a
fork that inherited the upstream mod's Forge ID would be offered the upstream
release by `update_mod` and overwritten with it. The consequence is visible in
`check_updates`, which reports such a mod as `skipped`, and in the catalog join:
`Catalog.classify` links a mod by name only when no catalog row carries its Forge
ID, and shows that row as `installed`, never as `update_available`. The accepted cost is
that an adopted mod, or an archive downloaded from the Forge by hand and installed
with `sptmod install --file`, is not linked for updates either. Nor does an
install from the Forge replace a disabled mod of the same name that has no Forge ID
or another one, unless it is forced: only the mod installed last under a name can be
enabled again. Identifying an unlinked mod would
mean guessing, and a wrong guess overwrites a player's own work.

**Reinstalling.** A rebuild is one step for the player, and nothing on the path
compares versions: what the folder offers now replaces what is installed,
whether or not the version string, the file names or the file count changed --
during development a rebuild usually carries the same version. Where the mod is
currently active, `install_local_source` hands its name to the install core as
the mod to replace. Removal and install are then commits of one switch under
one lock, and the conflict checks ignore the files that go with the old build.
Runtime data stays in the folders the new build uses. In the other folders, and where
the build ships a file of that name, it is kept as by a removal; an overwritten file
comes back at once as `<name>.kept`. A
mod that is disabled, removed or never installed needs no removal.

A build that cannot be installed -- a conflict with another mod, a refused write,
an unreadable archive -- leaves the installed build, its runtime data and the
History untouched. The folder keeps offering the mod, so installing again once the
build is fixed is the normal way forward.

**In the mod list.** A mod installed from a local source needs no handling of its
own to appear on the Mods page: it is one of the mods no cached catalog row
matches, so the `_local_entries` synthesis of `services/catalog.py` picks it up
like any adopted or hand-installed mod -- `local=True`, a name-derived negative
id, the installed version and no `latest_version`, with the disabled ones handed
in alongside the active ones. That mechanism is described with the catalog
service above; the row it produces -- marked "Local", no Forge affordance, with
Disable/Enable, Remove and Files unchanged -- under "Mods view behaviour" below.
Neither passage is specific to local sources, and both hold for them because the
install writes no Forge ids, which is also why `check_updates` reports such a mod
as `skipped`.

**Removing a folder.** `remove_local_source` uninstalls every mod that was
installed from the folder before it drops the folder from the registry: nothing
that came from a folder is left behind with no record of where it came from. The
converse does not hold -- removing such a mod on its own is an ordinary
`remove_mod` and never takes its folder off the list, because the folder still
offers the mod and installing it again is one click away.

**Service functions** (`services/localsources.py`, all with keyword-only
`store_path`; `InvalidMetadataError` for an unreadable store is possible in
every one of them and left out of the table). All four take the game directory
first, so every one of them can answer with the enriched list:

| Function | Purpose | Errors |
|---|---|---|
| `add_local_source(path, folder)` | register a project folder, idempotently | `InvalidPathError` |
| `list_local_sources(path)` | every folder with the mods it offers | — |
| `remove_local_source(path, folder)` | stop treating a folder as a source and uninstall the mods it installed | `LocalSourceNotFoundError`, every error a removal raises |
| `install_local_source(path, folder, mod, progress=None)` | install the newest build of one offered mod | `LocalSourceNotFoundError`, `LocalSourceNotBuiltError`, every error an install raises |

A listing reports per source: the folder, when it was registered, and one entry
per offered mod carrying its declared name and version, the archive it resolves
to, that archive's modification time, and the `ModInfo` this folder installed
from that build (in whatever state the installation has it) or none, plus the
active mods installed from the folder, which a removal uninstalls. A build and
an installed mod are paired by the `Mod-Source` trailer holding the folder path
and then by name; a single unpaired build and a single unpaired mod of that
folder are the same mod under a new name.
`install_local_source` answers with the installed mod, its files, the warnings
of the install, the archive it installed and whether it replaced an active
build; a folder that offers no mod of the requested name raises
`LocalSourceNotBuiltError`.

**Errors and RPC codes:** `LocalSourceNotFoundError`
(`LOCAL_SOURCE_NOT_FOUND`), `LocalSourceNotBuiltError`
(`LOCAL_SOURCE_NOT_BUILT`); a folder that does not exist reuses
`InvalidPathError` (`INVALID_PATH`).

**Surfaces.** CLI group `sptmod local` (`cli/local.py`) with `add`, `list`,
`remove` and `install FOLDER MOD`: `list` renders one table row per offered mod,
and a folder that offers nothing reads as "nothing built yet"; `remove` uninstalls the mods
that folder installed and says so, and states the other half -- removing such
a mod on its own never takes its folder off the list. RPC routes
`add_local_source`, `list_local_sources`, `remove_local_source` and
`install_local_source` (the last one long-running, with `operation_id`).
Frontend: four wrappers in `client.ts` and the "Local mods" section of the
Settings page, which picks a folder with the directory dialog
(`open({ directory: true, multiple: false })`), lists each folder with the mods
it offers, their versions and build dates, an "Install"/"Reinstall" button per
mod and "Remove" per folder, which confirms in a dialog naming the mods the
removal uninstalls, and says the same in its section text.

## Fika co-op

Fika lets several players share one SPT server: one machine runs it, the others
point their game at that machine. Which of the two a game folder is — `none`,
`host` or `client` — is a setting of that folder. A `host` folder is an ordinary
installation and launches through the local-server path; hosting means only that
the other players connect to the server it starts. A `client` folder starts no
server: the profile it plays, the sign-in and the mods all live on the host.

**Storage.** `platformdirs.user_config_path("sptmod", appauthor=False) /
"fika.json"` (`core/fika.py`), one document for the user, keyed by
`str(game_dir.resolve())` — the key the mod sets use (`modsets.store_key`), so
several game folders keep their own role. It is a file of its own rather than a
section of `modsets.json` because the two stores answer damage differently: a
mod set decides which mods a player runs, so an unreadable store fails loudly,
while an unreadable Fika store reads as "this folder plays alone" (the tolerant
`favorites.py` pattern) — a damaged setting must never stand between a player
and their game. It is deliberately not a file in the game repository, for the
same reasons as the mod sets: it would need whitelist changes, would surface in
the `game_files_changed` bucket with its SPT-version side effect, and would
compete with git as the source of truth about the installation. The price of the
tolerant read is the failure mode: a lost role degrades to a local launch, which
the player sees at once (the game plays alone) and repairs in the settings.
Writes rewrite the whole document through mkstemp + `os.replace`, keeping every
other game folder's entry, so a crash mid-write leaves the previous document
intact. Every service function takes a keyword-only `fika_path` seam, so no test
writes the real file.

On-disk shape:

```json
{"version": 1, "games": {"/home/user/Games/SPT": {"role": "client", "host_address": "192.168.1.20"}}}
```

Only the typed address is stored. `FikaSettings.base_url` — the address the game
is pointed at — is derived on every read, so an address that stopped being usable
keeps its text and loses its base URL, and the launch says what is wrong instead
of silently playing solo. A role the file does not name, or names unknown, reads
as `none`.

**The canonical address.** `canonical_base_url` (`core/fika.py`) and
`canonicalBaseUrl` (`frontend/src/lib/fika.ts`) implement one rule against the
same example table in both test suites: whitespace around the address is
dropped; an empty address stays empty (that is what "no host" looks like); a
scheme is kept when it is `http` or `https` in any casing and assumed `https`
otherwise; the address is refused when the host is empty, when user info is
present, when a `?` or a `#` appears anywhere (including a trailing one that
would open an empty query or fragment), when brackets hold anything but an IPv6
literal, when the path is anything but `""` or `/`, when the port is outside
1–65535, or when there is whitespace inside; the result is
`scheme://host:port` with a lower-cased host, the brackets of an IPv6 address
kept, and port `6969` when none was given.

| Typed | Base URL |
|---|---|
| *(empty)* | *(empty)* — no host set |
| `192.168.1.20` | `https://192.168.1.20:6969` |
| `192.168.1.20:7000` | `https://192.168.1.20:7000` |
| `http://pc.local` | `http://pc.local:6969` |
| `https://[fe80::1]:6969/` | `https://[fe80::1]:6969` |
| `ftp://pc.local`, `a b`, `:6969`, `pc.local:0` | refused |
| `pc.local?`, `pc.local#`, `[abc]`, `[1.2.3.4]:7000` | refused |

Python raises `InvalidMetadataError` for a refused address, the TypeScript twin
returns `null`; an empty address is `""` on both sides.

**The host's profiles.** `sptserver.host_profiles(base_url)` reads GET
`/launcher/v2/profiles` and maps the `Response` list into `RemoteProfile`
(`profileId`, `username`, `nickname` falling back to the username, `currlvl`,
`side`, `hasPassword`); an entry that is not an object or carries no profile id
is left out, and `httpx.HTTPError` becomes `LaunchError`. A client machine has
no profile files of its own — the `-token=` id belongs to the host's server — so
the list a player picks from has to come over the network. Certificate
validation stays off, exactly as for the local server: every SPT installation
generates its own self-signed certificate, the host's as much as the local one,
and the address is one the player typed deliberately.

**Service functions** (`services/fika.py`, all with keyword-only `fika_path`,
except `plan_fika_install`, which lives in `services/install_forge.py` and takes
`db_path`):

| Function | Purpose | Errors |
|---|---|---|
| `get_fika_settings(path)` | role, typed address and derived base URL of the folder | — (reads only, never fails) |
| `set_fika_settings(path, role="none", host_address="")` | store the role and the address, returning what was stored; role `none` stores an empty address without checking what was passed | `InvalidMetadataError` (address unusable, or `client` without one), `OSError` |
| `list_host_profiles(path)` | the profiles of the host, in the order it sends them | `FikaHostUnreachableError` (no usable address stored, or the host does not answer) |
| `plan_fika_install(path)` | the two Forge ids of Fika and one plan installing both | `NoCompatibleVersionError`, `UnresolvableDependencyError`, `NotAGameDirError`, `ForgeUnavailableError`, `ForgeApiError`, `GitError` |

The address is checked in `set_fika_settings`, while the player is looking at the
input, not when they want to play — except for the role `none`, which drops the
address unchecked so a folder can always go back to playing alone. The role is validated by pydantic at the RPC
boundary, so the service does not check it again.

**Installing Fika.** Fika is published as two Forge mods and both are found by
slug, never by a hardcoded id: `project-fika-server` ("Project Fika - Server",
the server mod) and `project-fika` ("Project Fika", the client plugin).
`catalog.find_by_slug` matches the slug casefolded — the slug is the stable name
in a mod's Forge address where the display name is not. Each half is resolved on
its own through the existing plan resolution (highest version compatible with the
installation's SPT version, full dependency resolution), because the halves carry
their own versions and their own dependencies; the two entry lists become one
plan, the server half first, every mod id appearing once, under the server plan's
`spt_version`. A slug the catalog does not know raises
`NoCompatibleVersionError("<title> is not in the mod catalog. Sync the catalog
and try again.")`. Installing is not a service of its own: the Settings page
confirms the combined plan once and then calls `install_mod` twice, the server id
first and the client id second, both under one `operation_id` so the progress
line runs through.

**Playing the host's mods.** The share code of a mod set carries no host address:
a set describes mods, the address belongs to the joining machine, so one code
serves every player and survives a host that moves. The joining player pastes the
code (or picks the file) in Settings, which calls `import_mod_set` and then
`apply_mod_set` on the imported name; `MOD_SET_EXISTS` asks for another name and
`MOD_SET_INCOMPLETE` opens the existing `ModSetDialog`, whose answers install the
missing mods by the Forge ids the set carries or apply the rest with
`ignore_missing`.

**Errors.** One new exception: `FikaHostUnreachableError`
(`FIKA_HOST_UNREACHABLE`, no `ErrorDetails` field) for a host that does not
answer as an SPT server and for a folder that joins a host without a usable
address. The rest reuses what exists: `LoginFailedError` (the host refuses the
profile — a password-protected profile cannot be played from another machine),
`LaunchError` (the host offers no profile with that id; no usable address at
launch time), `InvalidMetadataError` (the address is refused when it is saved),
`NoCompatibleVersionError` (a Fika half is missing from the catalog),
`ModSetExistsError` / `ModSetIncompleteError` (the shared set).

**Frontend.** `src/lib/fika.ts` holds the pure part: the three role options with
their labels and hints, `canonicalBaseUrl`, `hostLabel` (the host without the
default port: `pc.local`, or `pc.local:7000`) and `addressError` (the line under
the input, empty when the role can be saved). The Settings page has a "Fika"
section between Launching and Mod sets: three radios (No Fika / I host / I join a
host), the address input for `host` and `client` with its live error, Save, the
"Install Fika (server mod + client plugin)" button with the plan dialog, and the
"Apply the host's mod set" block (file path plus paste field, the pasted code
wins). The Profiles page reads `get_fika_settings` on mount; in the `client` role
it lists the host's profiles instead of the local ones — nickname, level, side,
a `ModSetEditor` and a Connect button, whose label comes from `launchAction(…,
hostLabel(base_url))` as `Connect to <host>` / "Connecting…". A password-locked
profile disables that button and carries the note that it cannot be used from
here as its hint. With a host label the stop hint becomes "Closes the game. The
host's server keeps running.", and the closing dialog says the same instead of
naming a server that is closed. Profile residues
and cleanup are work on local profile files and stay hidden there; a failed
profile list is one line with a "Try again" button. The `none` and `host` roles
render the local profile panels. The Mods view is untouched, including its "Fika
compatible" filter chip, which reports a mod's own compatibility flag and has
nothing to do with this setting.

**Unverified.** Client mode assumes the game needs nothing but the host's
`BackendUrl` in its `-config=` argument, which is what the official launcher
builds — this has not been checked against a live Fika session.

## Launching the game

All three game-launch service functions (`launch_profile`, `launch_status`,
`stop_game`) delegate to `core/launch/` and `core/sptserver.py`. The sequence
is: undo an interrupted change, if there is one → apply the mod set the profile
is bound to → port probe via GET `/launcher/v2/ping` → start `SPT.Server.*` if the port is free → poll readiness every 1 second with a 300-second bound → PUT
`/launcher/v2/login` (zlib-compressed body, `responsecompressed: 0` header) →
spawn the game client with the exact argv, cwd and environment from the official
launcher's logic → spawn a detached watcher that polls the process table every
3 seconds and closes the server when the game closes (if configured).

**A launch succeeds or leaves nothing behind:** each program is noted in the
state file as soon as it is started. Whatever fails or interrupts the launch
afterwards closes everything it started and puts the earlier notes back. After a
killed launch the notes name the server, so the app can still stop it and the
next launch finds it.

**Launch lock:** one launch at a time, through an operating-system lock on
`<game dir>/.sptmod-launch.lock` (`workspace.acquire_lock`, as for
`.sptmod-lock`). The system drops it when its holder ends, so a file left behind
blocks nobody. `stop_game` and the watcher hold it too until everything is
closed, because a server answers until it is gone; a launch in that moment is
refused and says what it would have to wait for. A stop never waits for the
lock: a launch in progress notices that it was stopped and undoes itself.

**Mod set:** `launch_profile(path, profile_id, stop_server_on_exit=True,
mod_set="apply", progress=None, *, store_path=None, fika_path=None)`. The `mod_set` parameter
decides what happens with the set the profile is bound to: `apply` refuses to
launch when the set names mods the installation does not have, `ignore_missing`
applies the rest of the set anyway, `skip` does not read the stored sets at all
and leaves the mods untouched. A profile without a binding is played with the
mods as they are and starts at the server phase. Otherwise nothing is started
before the mods are the set's: progress reports `modset` at 0 % with
`Applying the mod set for <nickname>` (the nickname from `list_profiles`,
the profile id when it has none), then the apply's own steps forwarded as
`modset` scaled into 0–4 % (`percent * 4 // 100`) so the server phase still
begins at 5 %. The apply's closing step is dropped, because its name is the name
of the launch's own final step and would look like a game that is ready to play.
Missing mods fail the launch with `ModSetIncompleteError`
(`MOD_SET_INCOMPLETE`, `details.name`, `details.missing`) before any process is
started; the caller installs the mods through the usual Forge flow or relaunches
with `ignore_missing`. A damaged mod set store fails every launch with
`InvalidMetadataError` — only `mod_set="skip"` starts anyway. `LaunchStep` gained
`MODSET = "modset"` as its first phase.

**Fika client mode:** after the mod set step the service reads the Fika settings
of the game folder. Role `client` hands the host's base URL to the core function
as its keyword-only `fika_host`; role `client` without a usable address fails with
`LaunchError("No usable address is set for the Fika host. Set it in the
settings.")` before anything starts; the roles `none` and `host` pass an empty
`fika_host` and take the local-server path above. With a `fika_host` the only
thing that starts on this machine is the game:

| Step | % | Message |
|---|---|---|
| `host` | 5 | `Contacting the host at <base URL>` |
| `host` | 40 | `Reading the profiles on the host` |
| `login` | 80 | `Signing in as <nickname>` |
| `client` | 95 | `Starting the game` |
| `done` | 100 | `The game is starting` |

The host is probed first (`GET /launcher/v2/ping`); anything but an SPT answer
raises `FikaHostUnreachableError` with the reason spelled out — nobody answering
("Ask the host to start their server, then try again."), no answer in time, or
something that is not an SPT server. Then the host's profile list is read and the
entry whose id is the launched one supplies the username and the player name; no
local profile file is opened, and an id the host does not offer is a `LaunchError`
naming it. The sign-in goes to the host, and the game is spawned by the same code
as a local launch with the host's URL as its `BackendUrl`, so argv, working
directory and environment are identical. `LaunchStep` carries `HOST = "host"` for
the two host phases; the result carries `server_pid=0` and
`server_started=False`, within the existing `LaunchResult`. The launch log gets
`Connecting to the host at <url>.` and `The host signed <nickname> in.`

**State file:** `<game dir>/.sptmod-launch.json` holds the running process
identities (server, client, watcher) along with `profile_id`,
`stop_server_on_exit`, `failure` (empty unless the watcher gave up waiting
for the game) and `mode` (`client` when the game was started on another player's
server, empty otherwise; a file without the key reads as empty, so a state file
from an older run stays usable). `mode` is what keeps a client-mode stop off the
host's server: nothing about it is remembered, so `stop_game` cannot close it,
and the watcher logs "The game was played on another player's server;
nothing to close here." instead of closing anything. `launch_status` reads `mode` the same way: in client mode it
reports no server at all, so a server running on the client machine for another
reason does not look like the one the game plays on. A server sptmod itself left
running here before stays noted beside the host game: stopping the game closes it
too, and when the game ends on its own it is an ordinary kept server again. The file is read and written atomically (mkstemp + os.replace,
the `favorites.save_favorites` pattern) and is a hint only — the process table
is the source of truth. Located in the game directory because every short-lived
process involved (launch call, status call, watcher) learns about the game
directory alone.

**Launch log:** `<game dir>/.sptmod-launch.log`, appended per launch and per
watcher decision, in plain language. It holds the server command and working
directory, the readiness poll summary (checks, seconds waited, last answer),
the login result, the client command with the `-token=` value replaced by
`<hidden>`, the environment keys sptmod set (values only for `WINEPREFIX` and
`PROTONPATH`) and the watcher's decisions; when the watcher gives up it also
appends the `game_processes()` snapshot and the wider
`game_dir.spt_process_sightings()` list (every process whose name or command
line mentions `tarko`/`spt.server`, with its first command-line token). The
client's stderr is redirected into this file, so a wrapper that refuses to
start says why. Every write is wrapped so `OSError` can never fail a launch,
and the file is trimmed to 200 KB from the front, dropping whole lines. A
client wrapper that exits within `CLIENT_EXIT_GRACE_SECONDS` (0.5 s) with a
non-zero code raises `LaunchError` naming the log file.

**Watcher:** Started as `python -m sptmod.watch <game directory>`, or in the
packaged build as the hidden command `sptmod watch <game directory>` (detached,
never awaited), it lives as long as the game does. Uses `sys.executable` so no
PATH or environment lookup is needed. It alone inherits the open descriptors of
its parent: an AppImage stays mounted only while a process holds the descriptor
its launcher left open, and without it the watcher would lose its own program
files as soon as the app is closed. Polls every 3 seconds and counts the game
as running when either the recorded client `(pid, started_at)` is alive (fast
path) or `game_dir.game_processes()` reports a process of kind `client`. This
matters on Linux, where the spawned pid is the umu/Proton wrapper that may exit
or be replaced while `EscapeFromTarkov.exe` keeps running under Wine. The
spawned-pid check is deliberately weaker than the one `launch_status` and
`stop_game` use: a live pid counts even when the recorded start time does not
compare equal, because stopping the server under a player in a raid is the far
worse error than a watcher that waits too long.

After the launch the watcher waits up to a 120-second grace period for a game
process to appear (both grace period and poll interval are injectable). If the
grace period elapses with no game and the spawned pid is gone as well, the
launch counts as failed: the server is closed under the usual rules and `failure` is
written to the state file (the file is kept, not cleared). If the spawned pid is
still alive it *is* the game or its wrapper, so the watcher keeps waiting on it
regardless of the grace period. Once a game has been seen, the watcher waits for
the last game process to disappear, then closes the server (if the launch set
`stop_server_on_exit` and the server was started by sptmod) and clears the state
file. A server sptmod started that stays up remains noted, without the client,
so the app can still stop it. The watcher acts only while the notes still name
its own game; a newer launch that took over is left alone.

**Stopping during a launch:** `stop_game` clears the notes first. A launch that
finds its notes or its server gone after it started the game fails with
"The launch was stopped." and closes the game again. A stop has nothing to clear
while a launch has noted nothing yet: until its server is started, when nothing was
remembered before (for SPT 5.0 that includes patching the game files), and on a
Fika host until the game is started (for SPT 5.0 that includes loading mod files).
Such a stop reports that there is nothing to close, and the launch goes on. The app
offers no Stop during a launch.

**Server reuse:** `launch_profile` will reuse a server that is already running
unless it fails to answer or the port is held by a different program. A program
that takes the connection but fails the TLS handshake, such as a plain HTTP
server, counts as one. An
already-running server that sptmod did not start is never stopped. One an earlier
launch started stays sptmod's: it can be stopped from the app and closes with the
game when the new launch asks for that. If such a server does not answer, it is
closed and a new one is started. While waiting for a server it started, a launch
takes two strange answers in a row for a busy port, because the SPT server opens
and closes its port once before it listens.

**Client arguments (identical on both platforms):**
```
-force-gfx-jobs native -token=<profile_id>
-config={'BackendUrl':'<base_url>','Version':'live','MatchingVersion':'live'}
```

The profile ID is the profile file's stem (== `info.id` in the profile JSON); the
login username is read from `info.username`; the display name for progress is
`characters.pmc.Info.Nickname`.

**Linux spawn:** via umu, with the absolute path of `EscapeFromTarkov.exe` as
umu's first argument (as the official launcher passes it), and environment
variables from `LauncherSettings.json`
(`WINEPREFIX`, `PROTONPATH`, env vars from `LaunchSettings` tokens and
`DefaultEnv`, plus `__NV_DISABLE_EXPLICIT_SYNC=1` which the official launcher
sets process-wide). `tokenize_launch_settings` mirrors the launcher's
`TokenizeLaunchSettings`: both quote characters open a run, `\"`/`\'` are
literal quotes, an unterminated run reaches the end, an empty run still yields
a token; a `DefaultEnv` value keeps its surrounding quotes stripped (either
kind). The working directory is the game root. If `LauncherSettings.json` is missing or unusable on
Linux, `LauncherSettingsError` is raised (Windows has no equivalent check);
for SPT 5.0 sptmod works out what is missing first, see below.

**SPT 5.0:** `GameLayout.is_il2cpp` alone decides about all of this; SPT 4 is
launched without any of it.

- *Check before anything starts* (`_prepare_spt5` in `launcher.py`, inside the
  launch lock): the .NET the server asks for, if this launch starts one, and on
  Linux the prefix, `umu-run` and a Proton build. What the official launcher did
  not write is worked out, so it need not have run once: the prefix is the one the
  game lies in, else the one umu itself would use (`WINEPREFIX`, `~/Games/umu/umu-default`),
  which it creates. A new installation in any folder can so be launched. A launch on a Fika host
  checks as soon as the host is known to have the profile. A bound mod set has
  been applied by then, as in every launch.
- *Client files* (`client_files.py`, right after that check): the patches of the
  installed SPT are applied, see below. The step is `client-files`, at 4 to 5 % of
  a local launch and 40 to 80 % of one on a Fika host. A game that runs is refused
  before; a server that runs may be reused, because patching only reads `SPT_Data`.
- *DLL overrides:* `winhttp=n,b` and `version=n,b` are added to
  `WINEDLLOVERRIDES` for each of the two DLLs the player did not name.
- *The long first start:* BepInEx generates `BepInEx/interop/` from the game and
  writes `assembly-hash.txt` there last, which takes minutes. Nothing in a launch
  takes that for a hang: the readiness bound concerns the server only, and the
  watcher waits as long as the started process lives, which also covers umu setting
  up a prefix. While that file is missing, the closing progress message says that
  the start takes several minutes and that the game should not be closed, and
  `launch_status` reports `preparing_files` for a game sptmod started. The mods
  banner and the Profiles tab then ask the player to leave the game open.
- *How far a game got:* when it ends, the watcher notes in the launch log whether
  `tushonka.log` (the sign that `version.dll` was loaded) and
  `BepInEx/LogOutput.log` are newer than the launch.

**Client files of SPT 5.0:** the game runs on a patched `GameAssembly.dll` and
`global-metadata.dat`. The patches lie in `SPT_Data/Launcher/Patches/` and so belong
to the SPT version; the two files are the game's and are never recorded. The
original stays beside each as `.spt-bak`, the name the official launcher uses, so
both can be used in turn. `.sptmod-client-files.json` notes the hashes of patch,
original and result, because `GameAssembly.dll` keeps its size.

| Found at a start | What happens |
|---|---|
| Result of the installed patch, as noted | nothing |
| A backup or file that is an original | patched from it, the backup made if missing |
| Patched for this SPT, no original kept | played as it is; the launch log says so |
| Anything else, or the wrong client version | refused, nothing changed or started |

What an original is, is decided by `ConsistencyInfo` (the game's own file list) when
it names the file, then by the note, then by the patch itself. Everything is built
under other names and flushed before the first file is replaced. Before that,
BepInEx's `assembly-hash.txt` is deleted, so it generates its files anew and
`preparing_files` is right. Then the folder is cleaned up as by the official
launcher (`BattlEye/`, `Logs/`, `ConsistencyInfo` and others, unless
`ExcludeFromCleanup` names them; `hwecho.dll` always).

A change of SPT and its undo do not touch these files: the next start finds another
patch and makes them anew from the original. The return to the state at setup puts
the originals back, see "Going back to the state at setup".

*Lock order:* the launch lock first, then the lock of the folder. A launch holds
both only while it patches, so no change of SPT swaps the patches meanwhile; the
return holds both throughout. Taking the launch lock never waits, except in the
watcher, which holds no other.

**Mod files of the server (SPT 5.0):** the client of 5.0 no longer downloads the
bundles of the server's mods and relies on its launcher for it. `bundles.py` does
that after the sign-in, on a Fika host as on a server of this machine: GET
`/singleplayer/bundles` lists them, `/files/bundle/<name>` sends one. The step is
`bundles`, at 80 to 95 %, and names count, file and megabytes.

- A file is here when `user/cache/bundles/<CRC-32>/<name>` has the listed size, or
  when `<mod>/bundles/<name>` has that size and the listed write time or checksum.
  These are the rules of the official launcher, so both share one cache. The cache
  is never recorded.
- The list may come from a stranger. A name that is absolute, holds `..`, a
  backslash, a drive or a reserved Windows name refuses the whole list before the
  first download, and links that lead out of the cache or the mod are not followed.
- A file is written beside its place, checked for size and CRC-32 (which the official
  launcher does not do) and renamed. Each gets three attempts, one after the other;
  the free space is checked first.
- No list (`404`, `null` or empty) means nothing to do. An unreadable list or a file
  that does not arrive fails the launch like every later step.
- `ClearCacheOnLaunch` of the launcher settings is not followed: sptmod never empties
  a cache.

**Windows spawn:** plain `EscapeFromTarkov.exe` with the working directory as the
game root. Process flags are `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP |
CREATE_NO_WINDOW` so nothing blocks and the process does not outlive the parent
console window.

**Detached spawn:** Both platforms spawn with all standard streams as DEVNULL so
no reader is needed. On POSIX, `start_new_session=True` (setsid) puts the child
in its own session; on Windows, the flags above have the same effect. This means
the game survives the exit of the short-lived RPC process and never receives
signals bound to that process group.

**Detecting the running game:** `game_dir.game_processes()` classifies a
process three ways, in order: its name contains a known name (substring,
case-insensitive), its name equals the first 15 characters of one (Linux
truncates `comm`, so the Proton client shows up as `EscapeFromTarko`), or the
program of its command line matches after splitting on both `/` and `\` —
the Proton client's `argv[0]` is `X:\Games\SPT\EscapeFromTarkov.exe`, which
`os.path.basename` does not split. A process whose command line cannot be read
is skipped. Since the spawned pid is only the wrapper on Linux, this scan is
not a fallback but the second half of the detection.
`stop_game` closes only what the launch state file recorded, identified by pid
and start time together, and the server only when `server_started_by_sptmod`
says sptmod started it rather than adopted one that was already answering. A
process the scan alone found is reported (`launch_status` sets `server_running`
/ `client_running` from it) but never signalled, and the `server_stoppable` /
`client_stoppable` flags say which of the two sptmod may close. Because the
recorded client on Linux is only the wrapper, the game frequently outlives it:
`stop_game` therefore looks at the scan once more afterwards, purely to say in
its `message` that the game is still running and has to be closed by hand.

**What sptmod deliberately does not do:** Pre-launch cleanup and patching for SPT 4
(its launcher deletes `BattlEye/`, `Logs/`, `ConsistencyInfo`, and others before
every start; a user must run the official launcher once to set up
`LauncherSettings.json` anyway, so cleanup can be done outside sptmod). Server log tailing or console
capture. Profile management beyond login. Multi-server support. The `LauncherSettings.json`
field `Servers[]` is ignored; only the local server is addressed.

**Error codes:** Four new exceptions map to four RPC codes — `LaunchError`
(`LAUNCH_FAILED`, server/binary missing, spawn failed, readiness timeout,
profile file unusable), `ServerPortBusyError` (`SERVER_PORT_BUSY`, port held by
a non-SPT program), `LoginFailedError` (`LOGIN_FAILED`, server does not know the
profile), `LauncherSettingsError` (`LAUNCHER_SETTINGS_MISSING`, launcher settings
missing or unreadable, Linux only). "Game already running" reuses the existing
`GameRunningError` (`GAME_RUNNING`). A launch on a Fika host adds
`FikaHostUnreachableError` (`FIKA_HOST_UNREACHABLE`), see "Fika co-op".

**Frontend:** Three new routes in the Profiles tab (Launch/Stop buttons per
readable profile with phase-progress display; Launch is refused only while the game
itself runs, Stop is offered only for a game sptmod can close, and when only a server
sptmod can stop is left, one line offers "Stop server") and the Mods view (running-game
banner, mod-row lock while the game or only the server is up, the banner naming
which). A launch refused with
`MOD_SET_INCOMPLETE` opens `ModSetDialog`, whose two answers install the named
mods or relaunch with `mod_set: 'ignore_missing'`. Settings page gains a "Launching" section with
one checkbox: "Stop the server when the game closes" (persisted in localStorage,
default true, passed as a parameter to each launch call).

## Updating SPT

**Release source.** SPT's release hosting is split across two GitHub repositories, and
`core/sptrelease/client.py` reads both: `SP-Tushonka/build` carries the current line (4.1.3 and newer),
`sp-tarkov/build` the older half (up to 4.1.2, published 2026-08-06, from an org that is archived but still serves
its releases and assets). sp-mod.com's own `/api/v0/spt/versions` splits the same way. Each source is read
anonymously with one GET of 100 entries (that covers every release a source ever published, so pagination is never
followed), so a listing costs two of the 60 requests per hour per IP. The results are merged de-duplicated by
version — the first source listed wins a collision, because the current repository is authoritative for any version
it republishes, even when the archived entry for that version is the one carrying an asset — and sorted by
publication date, newest first. A failure of
*any* source makes `SptReleaseClient.releases()` raise `SptReleaseUnavailableError`, so a short but
plausible-looking list can never reach the caller; what the *service* does with that failure is described under
"The stored release listing" below. A refusal that carries GitHub's rate-limit signal — `X-RateLimit-Remaining: 0`
with `X-RateLimit-Reset` as a unix epoch, or `Retry-After` in seconds, on a 403 or a 429 — raises the subclass
`SptReleaseRateLimitedError` instead, whose message names the hourly limit for anonymous requests, says that the
installation is fine and that this only needs waiting, and gives the local time it works again when the answer
carries one. Subclassing keeps every existing handler, exit code 18 and the `SPT_RELEASE_UNAVAILABLE` error code
working, so the distinction lives in the wording, which is the only place a player can act on it; a 403 without
those headers keeps the plain "not available right now (HTTP 403)" wording. The `Retry-After` parsing is a local
one — `forge/client.py` has its own, and the one-httpx-module-per-service rule outranks sharing four lines.
`SPTMOD_SPT_RELEASE_URL` replaces both defaults with one endpoint for mirrors and tests. Drafts, pre-releases and
entries without a readable `x.y.z` tag are dropped; a leading `v` on old tags is stripped. The required Escape from
Tarkov build is parsed from the release name (`SPT 4.1.2 (40743)`); when a name carries no build,
`<runtime>/SPT_Data/configs/core.json` of the unpacked release answers with the trailing component of
`compatibleTarkovVersion` (`0.16.9.40743` → `40743`). Release bodies are never parsed — their wording is
inconsistent across versions. Two sources were rejected. The Forge's `/spt/versions` does list every 4.x in one
page, but it mirrors the release metadata rather than hosting the releases; the download URLs, sizes and publication
dates come from the GitHub release APIs, so those are read directly. The installer feed `release.json` describes only
the newest release of each line, so it cannot be the list; it only completes it, as described next.

**SPT's mirrors.** GitHub lists 5.0.0 without an asset; the archive is only on SPT's mirrors. For a listed release
without an asset, `release.json` on `patcher`, `mirror` and `si.sp-tushonka.com` (asked in this order until one
answers) supplies the addresses and the checksum. It names only the line (`5.0`), so the version is taken from the file
name (`SPT-5.0.0-48982-6f2bddd.7z`). Releases with an asset keep it, versions GitHub does not list are ignored, and when
every listed release has an asset the mirrors are not asked. Only `https` addresses with a usable checksum count: `Sha256`
(hex) first, then `Hash` (base64 MD5, all that 5.0.0 has). The MD5 proves a whole download; that it is SPT's rests on
HTTPS. The manifest names no size, so a `HEAD` request asks the mirrors for it; an unknown size stays `None`. Nothing
here can fail the list: with all mirrors down those releases just have no download, and a silent host costs at most
10 seconds. `SptReleaseClient.manifest(name)` reads any manifest of these hosts (`mirrors.json` too), up to 4 MiB.

A refresh while no mirror answers keeps the downloads the stored listing knew.

**For other parts of the core:** `listing.installable_releases()` returns every published release with a download
(version, client build, size, addresses, checksum), and `download.download_release(release, progress)` returns its checked
archive. The latter is what `apply_spt_release` uses. `download.download_mirror_file(MirrorFile(...), target, progress)`
puts any other file of the mirrors at a path of the caller's choice, outside the download cache. Both work in the same
way: a file is hashed while it is read, takes its final place only with the right checksum, and is continued after a
stop. With checksums per chunk only the damaged chunks are fetched again by `Range`, up to three times per address. A
server that ignores `Range` sends the whole file, which repairs all of them at once.

**The stored release listing.** `core/sptrelease/cache.py` keeps the last listing as one JSON file in the user's
cache directory (`platformdirs.user_cache_path("sptmod")/spt-releases/<key>.json`, so `XDG_CACHE_HOME` relocates it
like every other cache), named by a hash of the configured source URLs and mirror hosts: a mirror named by
`SPTMOD_SPT_RELEASE_URL` neither reads nor overwrites what the default sources answered. There is **no expiry**. `list_spt_releases` serves
the stored listing and asks the sources nothing; only `refresh=True` fetches, and a successful fetch replaces the
stored copy. That is what makes one app run cost one fetch: the shell asks for the refresh at startup, every view
opened afterwards is served from the frontend view cache or, failing that, from this file, and the "Check for new
versions" button in Settings is the one way to fetch again inside a run. The sources allow sixty anonymous requests
an hour per IP and a listing costs two of them, so an app that refetched per view exhausted that budget in ordinary
use — the 403 this produced is the bug this design answers. The file is disposable: missing, unreadable, damaged,
half-written or stored under a directory that cannot be created all count as *nothing stored* and never raise, and a
write that fails changes nothing but the next call fetching again. The stored copy is written beside its place and
moved over it, so an ended process leaves the previous one whole. It carries the moment it was downloaded, which is
what the notice of a failed refresh names.

**A failing source never fails the list.** `list_spt_releases` reads `current_version` and `client_build` from the
game directory *first* and reports them whatever the network does — they are local facts, and a blank panel over a
failed request was the second half of the same bug. When the sources cannot be read it answers `source_ok=False`
with a plain-language `notice` (the same pattern as `checked`/`notice` on `SptCompatibilityReport`): with a stored
listing the releases stay on show and the notice adds the date they were downloaded on; without one the list is
empty and the notice is the failure message itself. A *version change* is never taken on an empty list:
`apply_spt_release` resolves against the same stored-or-fetched listing and raises `SptReleaseUnavailableError`
carrying that notice instead of "There is no published SPT x", and the CLI refuses before it even asks for
confirmation — over an *empty* list, not over `source_ok`, so a listing downloaded earlier is worked with like any
other; an empty list that nothing failed for (the installed series has no published release) is refused with
`cli/spt.py:NO_RELEASES` instead of an empty reason. And a version the *stored* listing does not know is looked for at the source once before it is called
unpublished, so a release published after the listing was downloaded installs without anyone knowing to refresh
first. A version the stored listing knows without a download is looked for in the same way, because the mirrors may have
been down when it was stored. If that look-up fails too, the raised message is the source failure plus the date of the listing, never
"there is no such version". "There is no published SPT x" is therefore only ever said after the source itself was
asked.

**Almost no release keeps its asset on GitHub** — an asset survives only on the newest patch of a line at the time its
repository stopped publishing that line (verified: 4 of the 86 merged releases have one; the 4.1 line has two,
4.1.2 from `sp-tarkov/build` and 4.1.5 from `SP-Tushonka/build`, plus 4.0.13 and 3.11.4; the mirror URLs in older
release bodies answer 404). `list_spt_releases` therefore reports every release of the installed series with a
`downloadable` flag, and the history undo — not a download — is the primary downgrade path. The UI and the CLI say
so instead of promising more.

**Another major version is never put in place.** A new major version needs another game client and other mods, so
`sptrelease/apply.py:new_installation_reason(version, current)` refuses it in both directions, and nothing overrides
that. It is the one rule: `apply_spt_release` raises its text as `SptReleaseUnavailableError` (step 2 below), the CLI
asks it before any prompt, and `list_spt_releases` carries it per release as `new_installation_reason`, which is all
the UI looks at. Releases of a *newer* major version are listed beside the installed series; older ones are not.
`latest` stays the newest release without a reason, so a new major version never hides an update of the installed line.
With an unreadable installed version there is nothing to compare, so no release carries a reason. A release of SPT 5 for
a folder of SPT 4, or the reverse, is then refused before its download by the kind of the folder, and once more after it
by the names of its files (step 7 below). The undo is not affected, except that it never leads from SPT 5 to SPT 4 or back.

**Applying a release** (`services.apply_spt_release`, one function for update and downgrade):

1. `detect_layout`, `Repo`, `ensure_installable` — the usual auto-snapshot of profiles, mod settings and changed game
   files, so there is a state to return to.
2. Resolve the version against the release list. Another major version raises `SptReleaseUnavailableError` saying that
   it needs a new installation. Unknown version, a version of another SPT series than the installed
   one (a series change means the other runtime directory, which only the official installer does) and a version
   without a published download all raise `SptReleaseUnavailableError` pointing at `https://sp-mod.com/installer`. When
   no mirror answered, whether there is a download is unknown, and the message says that instead.
3. **Mod check, before anything is downloaded.** The installed mods are judged against the resolved version (see
   "Judging the installed mods"); when any of them is incompatible, `SptModsIncompatibleError` names them and the
   change stops, unless the keyword-only `allow_incompatible_mods=True` says to go ahead. The guard sits after the
   resolution, so the refusals of step 2 keep their precedence and wording, and before the download, so a refused
   change costs no bandwidth.
4. Download (`sptrelease/download.download_release`) through the existing cache with the key
   `spt-<version>-<checksum>`, or `spt-<version>` without a checksum; both are non-numeric, so they cannot collide with
   the numeric Forge version ids. The archive is compared with its checksum before it joins the cache, and again when it
   is taken from there; for a GitHub asset that is its `digest`, and one without
   a digest is checked by its size as before. An address that is unreachable or has another file leads to the next. A
   continued part may stem from a wrong file, so when the result does not fit, the same address is asked once more for
   the whole file. If no address has the right file, the change is refused and nothing is kept or changed. What the
   progress callback raises stops the download, comes out unchanged and leaves the part for the next call.
5. Extract into the staging area. py7zr stays the primary backend; SPT release archives are LZMA2 + BCJ2, which py7zr
   does not implement, so `archive._extract_7z` falls back to libarchive-c on
   `UnsupportedCompressionMethodError`. Member names are validated in a first read pass before extraction, as for
   every other format. Without the system library the fallback raises `ArchiveError` carrying
   `LIBARCHIVE_INSTALL_HINT`, in the same shape as the existing rar backend hint.
6. **Client-build check, before anything is written.** The build the release needs is compared with the
   `ProductVersion` of `EscapeFromTarkov.exe` (`game_dir.read_client_build`: `-` counts as a separator like `.`, the
   second-to-last component is the build, `FileVersion` is read when there is no `ProductVersion`). A mismatch *and*
   an unreadable installed build both raise `ClientBuildMismatchError` naming the official installer — a deviation
   from the design's proposal to warn and proceed, because writing a program set the game cannot load is the worse
   outcome. Only a release that names no build and ships no readable `core.json` skips the comparison.
7. **Completeness check, before anything is written.** The release has to hold a server program, something below
   `SPT_Data`, something below `BepInEx/core`, every server program the game folder has now, and each of these files the
   game folder has now: `SPT.Server.dll` and `SPTarkov.Server.Core.dll` in the runtime directory,
   `SPT_Data/database/templates/items.json`, `winhttp.dll` and `doorstop_config.ini`. None of these files may be empty,
   and two runtime directories that map to the same place are refused. A wrapper folder is refused, not unwrapped. The
   `ArchiveError` names what is missing.
   The folder decides, not the release: when `GameLayout.is_il2cpp` says SPT 5, all of these files are required whether
   or not the folder has them, and so are `version.dll`, `dotnet/coreclr.dll`, `dotnet/System.Private.CoreLib.dll`,
   `BepInEx/core/BepInEx.Unity.IL2CPP.dll`, a zip in `BepInEx/unity-libs/`, `plugins/sptushonka/SPTushonka.Core.dll` and
   `patchers/sptushonka-prepatch.dll`. Antivirus programs delete some of them, and applying the installed release again
   brings them back. `SPT_Data/checks.dat` is not read: it lists 489 of the 2,603 files there, and its hashes need a new
   dependency. Before step 6, a release of SPT 5 for a folder of SPT 4 and the reverse are refused by the names of their
   files (`is_of_other_generation`), so also when no installed version can be read.
8. Under the game lock: `ensure_installable` again, then one switch deletes the program files the release no longer
   ships (in SPT 5 also in `dotnet/`, the zip in `BepInEx/unity-libs/` and leftovers of SPT 4's client files) and puts the
   include set in place, with the release's `SPT_Runtime/` prefix rewritten to the layout's runtime
   directory. Everything lands in **one** commit `spt: <version>` — no trailers, so the touched paths stay unowned by any
   mod and later changes to them classify as `game_files_changed`. Afterwards `sptmod.sptversion` is resolved again from
   the freshly written `SPT.Server.exe` and stored.
9. A re-apply of the version already in place writes the same bytes, leaves the tree clean and commits nothing: the
   result carries the version with an empty commit and no files.

**Judging the installed mods** (`services.check_spt_compatibility(path, version, *, db_path=None)`) is a seam of its
own, so a caller can show the verdict before it commits to a change. Its `SptCompatibilityReport` sorts the installed
mods into three name lists that stay distinct: `compatible` — the local mod list holds at least one version of that mod
declared for the target SPT version; `incompatible` — it holds versions of the mod but none for that version, which is
the warning and the only verdict that refuses anything; `skipped` — the list knows nothing about the mod, so there is
nothing to judge, which is reported but on its own refuses nothing. Mods are linked to list entries the way they are
everywhere else, by the Forge id of the install commit first and by name otherwise, and the verdict itself comes from
the catalog's own `supports(version, target)` rather than a second matching rule — so the catalog
rule that an *empty* constraint counts as incompatible holds here too. Two cases leave `checked=False` with a
plain-language `notice` and refuse nothing: the mod list was never downloaded (`Catalog.last_synced_at()` is `None`,
and the notice asks for the mod list to be downloaded), and it cannot be opened at all (`CatalogUnavailableError`,
caught here so it can never escape a version change). Refusing there would strand every player who has never synced,
because an unreadable list makes every mod unjudgeable; `checked` and `notice` exist so that the resulting empty
verdict does not read as an all-clear either. Neither notice names a command or an option, and neither does the
message of `SptModsIncompatibleError`, which names the mods and says to update or remove them or to change the SPT
version anyway: one and the same core text is read in the terminal and rendered verbatim in the desktop window, so a
hint only one of them can act on belongs to that transport rather than to the core (the CLI adds its own, see below).

**Undoing** (`services.revert_spt_update`): under the game lock, `ensure_installable` secures pending changes first, so
an SPT update made outside sptmod a moment ago can be undone itself. Then the target is selected: the youngest commit
with the subject `spt: <version>` or `snapshot: game files updated` that changes a server program and was not taken back
yet. That change decides alone; the undo never reaches for an older one instead. The undo is one commit
`Revert "<subject>"` with the trailer `Undoes: <commit>`, which is how a second undo knows to look at the change before.
An undo by an older version has no such trailer and is matched by its subject. Installed mods keep their files, because
such a change never contains any. The version is read from the restored files and stored; when they name none, the result
carries an empty version instead of the old stored one.

The undo refuses with a `GitError` and changes nothing when:

- there is no such change, or the state before it holds no server program, as in a folder set up before program files
  were tracked: "There is no SPT version change to undo.";
- the state before it is no complete SPT by the rule of step 7 (a server program, `SPT_Data`, `BepInEx/core` and the
  named files the game folder has now, or all of SPT 5). The message names what is missing. An SPT 5 set up by an
  sptmod that did not know it has no recorded `version.dll` and `dotnet/`. The next operation records them, after an
  update found at the same time, so they never pass for files of the version before it;
- it leads from SPT 5 to SPT 4 or the reverse, because the game itself is another one;
- other SPT files changed separately from it, so the versions would be mixed. That is a `snapshot: game files updated`
  without a server program, recorded after the change or within a day before it. For a `spt:` change only later ones
  count, because sptmod wrote the whole program set. `SPT_Data/configs/**`, the JSON files directly in the runtime
  directory and `doorstop_config.ini` never count, because players edit them, and neither does a file that is back to
  what it was. Outside changes within a day of each other that replace different server programs are parts of one update
  and are refused the same way;
- files have changed since: "Going back to the previous SPT version did not work: these files have changed since then:
  <paths>", with the paths carried on the error, or "…: the game folder no longer matches that state" when nothing is
  left to put back.

Accepted limits, both only after an update made outside sptmod was recorded while it was half copied: configuration files
of `SPT_Data/configs/` recorded separately keep the newer version after an undo, and an undo that leads back to such a
half-copied state restores that state.

`services.plan_spt_undo` describes without changing anything what the undo would take back — installed version, version
it goes back to, date — or gives the reason why it is not available, by the same rules. Files in the game folder that
belong to nobody are reported only by the undo itself.

**What a version change never touches:** player profiles and everything else under `<runtime>/user/`,
`BepInEx/config/**` (BepInEx and mod settings), and every plugin or patcher that is not SPT's own. These are
structurally outside `is_game_program_path`, so they are neither written nor deleted nor part of the commit; a
release that shipped such a file would have it dropped silently. SPT 5.0.0 ships two, `BepInEx/config/BepInEx.cfg` and
`com.bepis.bepinex.configurationmanager.cfg`: an update never writes them, but a new installation needs them from the
release, and `release_files` does not return them. The four loader files in the game root are matched by
name, case-sensitively, exactly as git applies the whitelist patterns.

**The mods are looked at twice, over two different questions.** Beforehand the service answers whether a mod has any
version for the wanted SPT version at all, and refuses over the ones that have none. Which mods then have an *update*
to fetch is the caller's job afterwards: the Settings page invalidates its cached views and points at the Updates tab,
the CLI prints the hint to run `sptmod update --check`.

**CLI:** `sptmod spt list` (table Version | EFT build | Released | State | Download, plus the installed EFT build;
it serves the stored listing, `--refresh` fetches a new one, and a source that refused is printed under the table in
words while the table, the installed version and the installed build stay on show),
`sptmod spt update <version>` and `sptmod spt downgrade [version]`, the latter without an argument being the undo.
Both changing commands confirm first unless `--yes`/`-y` is given, and the confirmation refuses on closed stdin, so
`--yes` is required for non-interactive use. `update` to the installed version installs it again, which brings lost files
back; it refuses an older one and `downgrade` one that is
not older (exit 2, typer's parameter error); when the installed version cannot be read there is nothing to compare
against and the direction check is skipped. Both also take `--allow-incompatible-mods`, kept apart from `--yes`
because the one waives a verdict and the other only waives a prompt. Both print the verdict before the confirmation
prompt: the incompatible mods by name, the unjudgeable ones as a secondary note, the report's `notice` when the check
could not run, and nothing at all when it came back clean — the player reads which mods will break before deciding,
not after. The verdict is asked for the resolved release version rather than the string that was typed, so `4.1` is
reported against `4.1.0`, and what resolves it is the release list the direction check has already fetched.
Bare `sptmod spt downgrade`, the undo, has no mod check. Its prompt names the versions and the date from
`plan_spt_undo`, and with nothing to undo it prints the reason instead of asking. Exit
codes: 18 `SptReleaseUnavailableError`, 19 `ClientBuildMismatchError`, 20 `SptReleaseWriteError`,
22 `SptModsIncompatibleError`, plus the inherited 3/4/5/10. Beside `EXIT_CODES` and keyed the same way, `ERROR_HINTS`
in `cli/base.py` maps an error type to a suffix that `handled()` appends to the printed `error: <message>`; its one
entry today points `SptModsIncompatibleError` at `--allow-incompatible-mods`, so a terminal user still learns the
exact flag while the shared message stays neutral.
A refused write or deletion of mod files or profiles is `ModFileWriteError` (`MOD_FILE_WRITE_FAILED`, CLI exit 21),
which names the file it stopped at, what the system said, and that the previous files are back.

**RPC:** `list_spt_releases` (request field `refresh`, response fields `source_ok` and `notice` beside the
releases), `check_spt_compatibility`, `apply_spt_release` (declares `operation_id`, reports
download/extract/copy progress via the existing `InstallStep` steps), `plan_spt_undo` and `revert_spt_update`. Error
codes `SPT_RELEASE_UNAVAILABLE` (503 in prose), `CLIENT_BUILD_MISMATCH` (409) and `SPT_MODS_INCOMPATIBLE`, whose
`error_details()` carries `spt_version` and `mods` so the frontend can name them; "nothing to undo" reuses `GIT_ERROR`.

**UI:** the Settings page gains an "SPT version" section (installed version, installed EFT build, a "Check for new
versions" button that is the only refetch inside an app run, the releases of the line with their required build,
date and state, per row an Update / "Go back to this version" / "Install again" button disabled with a reason when there is no
download or when the release needs a new installation, that reason also standing next to the button, and
"Undo the last SPT change"). The installed version and the EFT build are rendered from the response
whatever `source_ok` says, because they are read from the game folder and not from the network, and a response with
`source_ok=false` shows its `notice` as a warning above the table instead of blanking the panel; `sptError` stays
reserved for a call that genuinely failed. The page reads `list_spt_releases` through `frontend/src/lib/viewcache.ts`
like the mods view already did, so opening Settings twice in one run costs no call; the refresh button asks with
`refresh: true` and replaces the cached view. `viewcache.ts` shares the request itself, not only its result: a view
asking for a key another view is already fetching waits for that request, so a Settings page mounting before the
shell's startup fetch has resolved does not double it. `invalidate(gameDir)` drops the requests on their way too,
so the reload after a version change cannot be served with an answer from before it. The confirmation dialog names the safety snapshot
in plain language, warns that mods built for the other version may stop working, and carries the mod verdict for the
picked release: the incompatible mods by name in a scrolling list rather than as a bare count, the skipped ones as a
milder secondary note that gates nothing. While mods are incompatible, Continue stays disabled behind an unticked
"Change the SPT version anyway" checkbox, which resets when the dialog closes or another release is picked and passes
`allow_incompatible_mods` when it is ticked; Continue is disabled while the verdict is still being fetched as well,
so a fast click cannot slip past the gate. A verdict that could not be fetched fails soft, saying so while leaving
the change possible. The undo asks for no mod verdict. Its button is disabled with the reason while `plan_spt_undo`
answers that nothing can be undone. Opening its dialog looks the plan up again, Continue stays disabled until an
available one is there, and the text names the versions and the date. Only a lookup that failed leaves the undo possible,
and the dialog says so. The logic behind all of it (`needsModCheck`, `modCheckView`, `undoView`, `confirmBlocked`)
sits in `frontend/src/lib/spt.ts`, under the 100% `src/lib` coverage gate. The app shell
(`src/routes/+layout.svelte`) shows a dismissible startup banner when the newest release of the line is above the
installed version, and when a new major version is out, saying that it needs a new installation; the dismissal is
stored in `localStorage` under `sptmod.dismissedSptRelease` as the announced version strings, separated by a space, so
a later release shows the banner again. A failing release list keeps the shell quiet — only the Settings
page reports it. The shell's startup check is the one call that passes `refresh: true`, and it stores its answer in
the view cache, which is what makes the mods view and Settings share that single fetch.

**Known limitations:** the release list is refreshed only at app start and on the Settings refresh button, so a
release published while the app is open shows up after a refresh or a restart — a deliberate trade against the 60/h
anonymous budget. The libarchive fallback
needs the system library (`libarchive` on Arch, `libarchive13` on Debian/Ubuntu); on Windows it would need a shipped
DLL. The `ProductVersion` layout of a real `EscapeFromTarkov.exe` was derived from the official installer's source,
not read from a live install — the first live run should confirm it.

## Creating a new installation

A player creates a complete SPT installation in a new or empty folder from their own live Escape from Tarkov
(`services/new_installation.py`, `core/installation/`). The live game is only read, and sptmod never downloads the game:
without the player's own copy it stops with a plain message. An existing installation is never changed; another major
version of SPT always gets a folder of its own.

### Finding and reading the live game

`live_client.py` looks in every Steam library (app 3932890, subfolder `build`; native, Flatpak and Snap Steam), then in the
registry entry of the Battlestate launcher, on Linux read from the `system.reg` of each prefix: `WINEPREFIX`, `~/.wine`,
the Proton prefixes of every Steam library, `~/Games/umu` and the prefixes Lutris names. A place that is missing,
unreadable or malformed is skipped. A folder picked by hand always works. An SPT folder is refused, and so is a game whose
exe and `ConsistencyInfo` name different builds, because an update is under way. Links inside the game are refused too: they
could lead anywhere.

`ConsistencyInfo` lists the files of the client with size and `Checksum`, the sum of all bytes as a signed 32-bit number;
clients up to 0.16.x carry `Hash`, an MD5. It proves completeness against damage, not against tampering. The file lists
itself with a wrong size; `read_consistency` leaves that entry out for everybody.

Names (in any casing) and sizes are compared with that list; contents are not read. A listed file the game cannot do without
is a refusal when it is missing or has another size: one marked `IsCritical`, one directly in the game folder, or anything
below `EscapeFromTarkov_Data/il2cpp_data`. Any other is one sentence in `warnings` of the plan and the result, which the
player can accept. So is a game without a readable list. Files the game does not list are normal and never mentioned.

The game and the new installation must not lie in one another. Folders are compared by device and inode and not by path, so
a mounted folder or another casing is recognised. A mount of a folder *inside* the game is not.

The verdict compares builds: `fits`, `newer`, or `too_old`. A game that is too old cannot be used; SPT's patches only lead
back in time, so the player has to update it first. For a newer one the copy is turned back (see below). Whether a creation
can start is `ready` alone, never the verdict: a newer game is not ready when no published patches lead to the build. The
message then says whether the game has to be updated first or SPT has not published the patch yet.

### The steps

| Step | What happens |
|---|---|
| `check` | The game, the folder and the space. `plan_new_installation` does the same without writing and names steps, download size, needed and free space. |
| `copy` | Everything except `Logs/` and `*.bak`. On Linux files share their data with the original where the file system can (`FICLONE`), on Windows the system's own copy does. Never a hard link: a later write would change both. |
| `patch-download` | Only for a newer game: every file the patches need, checked by its SHA-256. |
| `patch` | Only for a newer game: the patches are applied to the copy, one after the other. |
| `download` | The release archive, from `sptrelease/download.py`, kept in the download cache. Checking its checksum is reported as this step too, so progress never goes back in the plan. |
| `extract` | Unpacked beside the copy, checked to be a whole SPT for the needed build, then moved over it. The *whole* release is taken, `BepInEx/config` included, because updates never write that. Links, a `.git` and archives over 20 GB unpacked are refused. Nothing downloaded is run. |
| `setup` | Everything moves to its place, then the folder is set up in sptmod. |

The releases come from `sptrelease/listing.py`; offered are those from 4.0.0 on that name their client build.
`list_installable_releases` and a plan without a version ask the source. A plan or creation with a version uses the stored
listing and asks only when the version is not in it. An archive nobody names the size of (5.0) counts as 1.0 GB.

Progress percentages count within a step. The steps are a plain list, so later stages add theirs to it.

### Turning a newer game back

`route.py` reads `mirrors.json` and takes the fewest patches that lead to the needed build. `patches.py` reads that list and
the documents as untrusted input: https only unless `SPTMOD_SPT_MIRROR_URL` names the host, exact checksums and sizes, no path
that could lead elsewhere. Documents are kept in the cache as `patch-documents/<sha256>`, downloads beside the copy in
`sptmod-unfinished/patches/`, each patch's until it is applied.

`patching.py` applies one patch. Every original is proven against the `ConsistencyInfo` of the copy before the first change,
and every result against the one the patch brings before it replaces anything. So a file is always an original or a proven
result, and repeating the call goes on. Original and result can have the same size and byte sum; then the lists cannot tell
them apart, and the SHA-256 of the result is noted down first. The release is only added to a copy whose `ConsistencyInfo`
names the needed build.

- The chosen patches and how many are applied are part of `state.json`. A continued creation keeps them, unless the game was
  updated before its copy was complete. A state without them is one from before patches.
- SPT may withdraw a patch. While none is applied and some of the downloads are missing, a continued creation looks at the
  published list: when the chosen patches are gone from it, it takes the ones offered now and completes the copy for them,
  where whole files count as done. While the list cannot be reached, nothing changes. Once a patch is applied, the choice is
  final, because the copy fits no other patch any more.
- What the first patch removes or replaces as a whole is not copied. Later patches cannot be used for that, because each result
  is checked as a whole client.
- Only files a patch changes are proven by content, and only after the copy and the download; one that is damaged or modified
  is a refusal then. Damage of the same size in a file no patch touches is not noticed. Files the first document changes by a
  delta of their own have to be there with their size before anything is copied; what bundles change is not known then. A
  missing file no patch touches and the game can do without stays the accepted warning (`live_client.is_needed` decides).
- The space for patched files is estimated until they are downloaded (half the game when the copy shares its data, otherwise
  its largest file), then worked out from the patches and checked before the first change.
- While a delta is applied to one file, a request to cancel waits for that file.

### Interruption

Everything is built in `<target>/sptmod-unfinished/`. Its `state.json` names the game, the version and the finished steps,
and is written only after what it speaks of is on the disk. The entries move up at the very end, the server folder last.

- While `state.json` exists the folder is unfinished: setup, status, launching and every operation on mods refuse it and say how
  to continue. Only `create_new_installation` works in it, one call at a time (operating-system lock).
- Calling it again with the same game, version and folder goes on. A copied file counts as done with the size and time of
  the original, so an update of the game in between copies what changed.
- `begin_setup` records that `.git`, `.gitignore` and `.sptmod-lock` are ours before setup creates them. One that was there
  already is refused and stays untouched.
- `cancel_new_installation` leaves a request in the folder, which the running call finds before every file and every 16 MiB.
  It ends with `InstallationCancelledError` and can be continued. During a stalled download, and on Windows during one large
  file, that takes until the system returns. Unpacking the release cannot be cancelled in the middle; the request counts
  once it is unpacked.
- Closing the app stops the creation at its next progress report (`needs_reader` of its `RpcSpec`): it can take an hour, and
  nobody could see or stop it any more. Every other RPC function finishes its work.
- A link or junction anywhere in `sptmod-unfinished` is refused by name before anything is changed, because going on behind
  it would change something else.

Accepted limits: a kill at the very last step can leave an empty `sptmod-unfinished` beside a complete installation. Windows
does not tell whether a copy shares data, so the needed space is estimated without it. Tested with synthetic games only.

## Moving to a new installation

A player with an SPT 4 installation moves into a new one of a higher version (`services/move.py`). Both have to be set up in
sptmod. In every function `path` is the new folder and `source` the old one.

**The old installation is only read.** `status()` and the repair of a damaged history would write there, so a folder with an
interrupted change or a lost newest commit is refused with "open it in sptmod once". No lock is taken in it. The two folders
are compared by device and inode (`refuse_overlap`), and the new SPT has to be higher, because a profile cannot go back. An
old version nobody can read counts as older only between SPT 4 and SPT 5, which their files tell apart.

**`plan_move`** changes nothing in either folder and judges:

| Profile | Meaning |
|---|---|
| `ready` | Can be copied. |
| `same` / `there` | The new installation has it, identical / with other content. |
| `unreadable` | No valid JSON object, or a name that is no profile ID: the server would not load it. |

`unproven` marks a profile last used before SPT 4.1.7, or nobody knows when: only from there on is it known that the content
of missing mods is kept aside.

| Mod | Meaning |
|---|---|
| `ready` | The mod list has a version for the new SPT. |
| `installed` | The new installation has it, by link, or by name while one of the two has no link. |
| `waiting` | Linked, but no version for the new SPT, or not known without a mod list (`checked` false). |
| `blocked` | There is a version, but `plan_install` fails, for example because a mod it needs has none. |
| `unlinked` | No link; `candidates` are the suggestions that have a version for the new SPT. |

The parts of one mod that share a link are one entry. The Forge is asked once per mod that has a version. When it cannot be
reached, the rest of the plan stands and `notice` says what was not checked.

**`apply_move`** checks every ID first and then works in this order: the record, the settings of the launcher
(`core/old_settings.py`), all profiles in one change, then one `install_mod` per mod. No file of a mod is ever copied, and
changed settings of mods are only listed, for the player to redo. Each step skips what is there, so the same call completes
after a kill, and the app can call it once per mod. A profile with other content stays, unless it is in `replace_profiles`;
then it is copied into the game's own backups folder first.
The record keeps the SHA-256 of what a moved profile took the place of. One that has another content later was
changed since (`changed_since_move`), so `--replace-profile` with `--yes` leaves it alone: the player has to be asked
again. The command line calls `apply_move` per mod as well and says after each call what was moved.
A Forge that does not answer is asked only once (`waits_again`); the command line then moves the profiles alone. A mod that fails is reported in `failed` and the rest goes on.
Only an error about the folder itself
ends the call, and the Forge being out of reach, because every other mod would wait for the same answer. What is reported as moved is read from the folder afterwards.

Everything it did are normal changes of the new folder, so removing a mod and going back to the state at setup undo it.

**The record** (`core/moves.py`, `moves.json` beside `modsets.json`) holds the old folder, its version and the mods active
there at the last move, with the Forge mod the player chose for one without a link. That choice is never written into the old
folder. `list_waiting_mods` judges the record by the cached mod list as it is now, without a request, so it works when the old
folder is gone. It cannot say `blocked`, and it has no candidates for unlinked mods; `plan_move` has both.

**The screen** is `MoveInstallation.svelte`, a section of the Settings page. It updates the mod list before it plans; when
that fails, it plans anyway and says so. The run (`src/lib/moveinstallation.ts`) calls `apply_move` once with all profiles
and then once per mod, so "Stop" takes effect after the current mod. It keeps the folders it began with, whichever folder is
opened meanwhile, and counts as a run in `operations.ts`. A failed mod is listed and the rest goes on. An error of the call
stops the run, and "Continue" repeats that call, for the profiles with their replacements. Once the profile call worked,
neither is sent again. Profiles that are `same` are always sent along, because the next call may first take back what an
interrupted one wrote. The sentence that the launcher
settings were there already is dropped from every call after the first, which has just written them. The screen does not
offer `share_prefix` or the candidates of unlinked mods: those mods have to be linked in the old installation first.

## Desktop app (Tauri) and RPC

- The Tauri v2 desktop app runs `sptmod rpc <name>` as a child process,
  marshaling JSON request/response over stdin/stdout. Exit code 0 = success;
  1 = core exception mapped to RPC error code and details; 2 = request error
  (validation, unknown function). Child binary in this order: env `SPTMOD_CLI`
  when set and non-empty, else the bundled sidecar under the app's resource
  directory when it exists, else `sptmod` on PATH (`uv tool install
  --editable .`). See "Packaging and updates".
- RPC response envelope: `{event:"result",data:T}` or `{event:"error",data:{error,code,details}}`.
  Long ops emit zero or more `{event:"progress",...}` lines (ProgressEvent fields);
  `operation_id` is generated and echoed back. Progress and final result/error lines
  are NDJSON on stdout; stderr carries only free-form diagnostics (tracebacks) and
  is never parsed.
- Rust-only error codes: `unknown_function` (not in FUNCTIONS list), `unreachable`
  (binary not found / spawn failed), `bad_output` (no parseable final result line).
- The RPC functions are declared as `FUNCTIONS` in rpc.rs. `client.ts` has one
  camelCase wrapper per function the frontend calls; `install_from_archive` has
  none.
- Plugins: dialog (native folder/save/open), fs (write text file), opener (URLs),
  clipboard-manager (copy), plus process and updater registered in `setup`.
  Capabilities in `src-tauri/capabilities/default.json`.
- Setup flow is ONE step (path — no login). Folder picking: native OS dialog
  via Tauri plugin → name+fingerprint → `locate_directory` search; fallback
  `list_directories` browser; text input always works. `ALREADY_INITIALIZED`
  proceeds straight in. The screen says that setup records the folder as it is now
  and that nothing earlier can be restored. It calls `init_game_dir` without
  adoption, shows `warnings` and every `not_adopted` mod with its reason, and then
  calls `adopt_mod` once per ticked mod. A mod that could not be adopted is named
  with the reason, and the player can always continue.
- Mods view: filter bar of AND-combined toggle chips (New = first_seen_at
  within 14 days; Featured; Installed includes disabled; Favorited; Update
  available; Disabled; Compatible with SPT version client-side over unfiltered
  browse call; Fika compatible per-version flag or mod-level fallback; Client/
  Server/Hybrid mod types from installed mod metadata; category dropdown;
  text search client-side; sort; "Clear filters"), counts show leave-one-out.
  Filter state in module (survives route nav, not app restart); default
  compatible-only. Sortable column headers, thumbnails/teaser, install plan
  confirmation (mod + deps + sizes), RPC progress via Tauri event listener,
  force-retry dialogs rendering conflicts/residues/partial installs. Rows linked
  to installed mods BY FORGE ID first (trailer name ≠ catalog display name!),
  name fallback only for a mod no row carries the id of; all actions use the installed trailer name.
- Mods view lists the `manual_mods` of `status` under "Not managed yet"
  (`UnmanagedMods.svelte`), each with an "Adopt" button.
- Detail dialog (click the mod name): stats, category/flag tags, license and
  source links, dates, description, version table with per-version Fika
  compatibility (compatible/incompatible shown as tags).
- Mods view shows a result count line below the table ("1 result" for a
  single row, otherwise "N results").
- Settings page: sections Game directory, SPT version, Appearance (theme
  select: system, light, dark), Launching, Fika, Mod sets, Export the mod
  list, Import a mod list, Catalog cache (two actions: clear cache alone, or
  clear cache + remove downloaded mod files) and Updates. A left sub-nav links
  the sections by hash; the active entry follows `page.url.hash`. The SPT
  version section lists the releases of the installed line and of newer major
  versions with the required Escape from Tarkov build and applies or undoes one (see "Updating SPT"); the
  app shell carries the dismissible startup notice when a newer release exists.
  The Game directory section offers "Go back to the state at setup". Its dialog
  looks the plan up again and names the mods and profiles that go, change and come
  back. The text promises the return only when the plan says it is available;
  otherwise the button is disabled next to the reason. Looking the plan up does not
  block the rest of the page.

## Packaging and updates

### The Python core as a PyInstaller sidecar

- The bundle ships the Python core frozen by PyInstaller (`packaging/sptmod.spec`,
  entry `packaging/sptmod_entry.py`), built into `src-tauri/sidecar/` (untracked)
  with `uv sync --group build` followed by `uv run pyinstaller packaging/sptmod.spec
  --noconfirm --distpath src-tauri/sidecar --workpath packaging/build`.
- ONE-DIR, not one-file: measured 277 ms per RPC call against 427 ms for the
  one-file build, which unpacks itself on every spawn (61 MB vs 27 MB on disk).
  Console mode is mandatory — a windowed build has no stdin/stdout pipes.
- A one-dir build is several files and `externalBin` takes exactly one file per
  target triple, so the sidecar travels as a bundle resource:
  `"resources": {"sidecar/sptmod": "sidecar"}` → `$RESOURCE/sidecar/sptmod[.exe]`
  next to its `_internal/`. tauri-build resolves resource paths at compile time
  and a missing `src-tauri/sidecar/` is a hard build error (ResourcePathNotFound),
  so the declaration lives in the overlay `src-tauri/tauri.bundle.conf.json`
  instead of `tauri.conf.json`: a fresh checkout runs `cargo build`, `cargo test`,
  `cargo clippy` and `cargo tauri dev` without the sidecar, and bundle builds merge
  the overlay in with `cargo tauri build -c src-tauri/tauri.bundle.conf.json`
  (`-c` takes a file path as well as inline JSON and may be repeated; later values
  win). Without the overlay `cargo tauri dev` copies no resources, so dev runs
  resolve `sptmod` on PATH — which debug builds prefer anyway.
- Resolution order (`driver::resolve_binary`, pure and unit-tested): `SPTMOD_CLI`
  when set and non-empty, then the sidecar below the resource dir when it exists,
  then `sptmod` on PATH. The env var stays first so the documented escape hatch
  keeps working in shipped builds; `rpc()` supplies
  `app.path().resource_dir().ok()`. On Windows `driver::call` spawns with
  `CREATE_NO_WINDOW` (0x0800_0000), otherwise every RPC call flashes a console.
- The sidecar does not cover `git` (repo.py shells out to it; the deb declares it
  as a dependency, Windows needs Git for Windows on PATH) and no rar backend
  (`unrar`/`bsdtar`, see `archive.RAR_INSTALL_HINT`).

### One version, two files

`[project].version` in `pyproject.toml` is the source of truth. `src/sptmod/__init__.py`
`__version__` (which `sptmod version` prints) and `[package].version` in
`src-tauri/Cargo.toml` must equal it, and `src-tauri/tauri.conf.json` must NOT
carry a `version` key — Tauri v2 falls back to the crate version only while that
key is absent. `tests/test_version_agreement.py` checks that `sptmod version` prints
the pyproject version; the Cargo and tauri.conf.json conditions are enforced by the
release workflow before it builds.
`frontend/package.json` is private and stays out of the rule.

### Bundles

`bundle.active` is true with targets `deb`, `appimage`, `nsis`, `msi` and
`createUpdaterArtifacts: true`. The bundler signs updater artifacts for AppImage,
msi and nsis only, so a deb install downloads the AppImage artifact and rejects
it ("invalid updater binary format"); `updatestate.describe` turns exactly that
failure into "Automatic updates are only available in the AppImage build —
download the new version from the releases page."

### Updater

- `tauri-plugin-updater` and `tauri-plugin-process` are target-gated dependencies
  and registered inside `setup`, each non-fatally: a plugin that fails to
  initialise prints one line to stderr and the app runs on without update checks.
- Permissions: `updater:allow-check`, `updater:allow-download-and-install` and
  `process:allow-restart` in `capabilities/default.json`; `getVersion()` needs
  nothing beyond `core:default`.
- No raw plugin text reaches the window: `updatestate` matches the plugin's Rust
  error strings against a pattern table and renders a plain sentence per case
  (deb package mismatch, unreachable release feed, no artifact for this system,
  signature/verification), with a generic "could not be downloaded" fallback for
  everything unrecognised.
- A checked `Update` owns a Rust-side handle. `updater.ts` closes the one it
  holds before it stores the result of a new check and again after an install,
  and a failing `close()` is swallowed so it cannot turn a successful check or
  install into an error.
- `plugins.updater.endpoints` is
  `https://github.com/phlppbmm/spt-mod-manager/releases/latest/download/latest.json`
  — the repository `release.yml` publishes to, which is what its endpoint guard
  compares against. `plugins.updater.pubkey` is no longer the throwaway
  placeholder key that guard rejects. Whether the matching private key sits in
  the `TAURI_SIGNING_PRIVATE_KEY` secret is not visible from the repository;
  README "Release" describes the key pair.
- `+layout.svelte` runs one check on mount and renders `startupNotice(state)` —
  a non-blocking line linking to `/settings#updates`, empty for every state but
  `available`, so a failed startup check is silent. The Updates section of
  Settings shows the installed version, the manual check, download progress and
  a restart button once an update is installed.

### CI

`.github/workflows/ci.yml` runs on push and pull request with eight jobs: `python`
(pytest --cov, ruff, ty, pyright, pylint), `blackbox` (the black-box suite
against the CLI from source), `frontend` (check, vitest with
coverage, the component suite with coverage, build), `sidecar` (matrix
Linux/Windows: build the frozen CLI, then
smoke-test `sptmod version`, `rpc list_directories` and an offline
`rpc search_catalog` against a scaffolded game directory, upload as artifact),
`blackbox-packaged` (the black-box suite against the Linux sidecar), `rust` (`cargo build` + `cargo test` against the CLI
from source, no sidecar needed), `app` (matrix Linux/Windows, needs sidecar and
frontend, full `tauri build`, on Linux `apptest/` against the Debian package) and
`workflows` (actionlint). `app` downloads the sidecar artifact and restores its
exec bit because upload-artifact drops file permissions; it passes
`-c src-tauri/tauri.bundle.conf.json` to bundle the sidecar and overrides
`bundle.createUpdaterArtifacts` to false, since the CLI aborts without a signing
key. `app` uploads the resulting packages (deb and AppImage on
Linux, msi and nsis on Windows) as `bundle-<os>`, kept for seven days — unsigned
test builds of that commit, not release artifacts.

Linux-only by design, and therefore never proven on Windows CI: the pytest suite
(POSIX shell stubs, `chmod 0o000` cases, `/proc`) and its 100% coverage gate (the
`sys.platform == "win32"` exclusion only covers the excluded clause itself), plus
`blackbox/`, `apptest/` and `cargo test` (the Rust test files use `std::os::unix`). Windows CI proves that the
sidecar builds and runs and that the desktop app compiles and bundles. Only CI can prove the
Windows installers, `CREATE_NO_WINDOW`, and the signed `latest.json` that
`.github/workflows/release.yml` produces; a real self-update has not been
exercised yet.

`release.yml` triggers on `v*` tags, builds the two platforms with
`max-parallel: 1` (tauri-action rewrites `latest.json` read-merge-delete-upload,
so parallel platforms would drop each other's entries), passes
`-c src-tauri/tauri.bundle.conf.json` through tauri-action's `args` so the sidecar
is bundled, and uploads installers and manifest into a draft release. Two guards run before anything is built: the job
fails when `plugins.updater.endpoints[0]` is not
`https://github.com/$GITHUB_REPOSITORY/releases/latest/download/latest.json` —
the configured endpoint is compared against the repository actually being
released, so a fork or a rename that would keep updating from somewhere else is
caught as well — or when `plugins.updater.pubkey` is still the throwaway
placeholder key, and it fails when the tag is not `v` plus the `pyproject.toml`
version.

## Frontend design system

The redesign brief and its visual reference live in `docs/design/`; the README
there lists what is implemented and what is not. What exists:

- **Tokens.** `src/lib/styles/tokens.css` is the single source of colours,
  spacing, type, radii, shadows and z-indices as CSS custom properties. The
  light palette sits on `:root`, the dark palette on `[data-theme='dark']`.
  Each block sets `color-scheme` (`light`/`dark`), so native controls and
  scrollbars follow the theme — this is what fixed the unreadable native
  selects in dark mode. Later additions: `--text-base` (14px, the body size),
  `--page-gutter` (32px), `--row-height` (44px), `--z-popover` (60),
  `--subnav-width` (200px) and `--select-arrow`, the inline SVG chevron for
  native selects, defined once per theme.
- **Theming rule.** Components never hard-code colours; they reference tokens.
  Native controls (`input`, `select`, `option`, `checkbox`, `progress`,
  scrollbars, focus rings) are styled once, globally, in `base.css`, together
  with the global utility classes `.btn-*`, `.badge-*`, `.chip`, `.panel*`,
  `.page-*`. Per-component `<style>` blocks carry layout only.
- **Theme state.** `src/lib/theme.ts` holds the preference `system|light|dark`
  under the localStorage key `sptmod.theme`; `resolveTheme` maps `system`
  through `prefers-color-scheme`, `applyTheme` writes `data-theme` on
  `<html>`, `watchSystemTheme` follows OS changes while the preference is
  `system`. Because the layout is prerendered, an inline script in
  `src/app.html` applies the stored (or system) theme before first paint; it
  repeats the key literal since it cannot import from `theme.ts`. The layout
  toggle and the Settings select both apply the theme; each keeps its state in
  sync by observing the `data-theme` attribute (MutationObserver) rather than
  trusting its own last write.
- **App shell.** `src/routes/+layout.svelte` renders the undecorated window:
  the top bar, then the nav row Mods / Profiles / History / Settings (active
  entry = filled pill), then the body — an optional sub-nav column plus the
  routed content. The layout subscribes to the sub-nav channel on mount and
  unsubscribes on destroy; the sub-nav heading is the label of the current nav
  entry. The top bar, brand and spacers carry `data-tauri-drag-region`; the
  buttons do not, so they stay clickable. Window controls go through
  `src/lib/window.ts` and need the four `core:window:allow-*` permissions
  (`start-dragging`, `minimize`, `toggle-maximize`, `close`) in
  `src-tauri/capabilities/default.json`. The SetupScreen renders inside the
  shell like every other route.

### Component map (`src/lib/components/`)

- `TopBar` — brand, game-folder switcher, centered search input, sync button,
  theme toggle, window controls. The input writes into the mods filter after a
  250 ms debounce, is disabled while no view claims search, `/` focuses it from
  anywhere outside a text field, Escape leaves it.
- `GameDirMenu` — shows the last segment of the game folder path; its menu
  shows the full path and a "Change folder" button that goes to Mods and
  requests the folder change there.
- `CommandPalette` — the Ctrl+K (Cmd+K) overlay the layout always renders:
  one input, a grouped result list (Go to / Actions / Mods) and "No matches".
  Arrow keys move the highlight, Enter runs the entry, Escape closes and
  returns focus where it was; Tab is swallowed, so the input keeps the focus.
  It reads the mod rows from `shellstate`, loads the profiles from the same
  cached `list_profiles` view the Profiles page fills, and turns an entry into
  a route change, an intent, a filter reset or the theme toggle.
- `SubNav` — the left column the layout renders when a page publishes entries;
  a click emits the selection back to that page. Only Profiles publishes
  entries; the mod list relies on `QuickTabs` alone and keeps the store empty.
- `PageHeader` — title, optional subtitle, and the `aside`, `secondary` and
  `primary` action snippets.
- `QuickTabs` — the underlined tab row All / Installed / Updates / Favorites /
  New above the mod table.
- `FilterBar` — the active pills, the "Add filter" pill and "Clear filters";
  a pill picked from the add menu is shown with "Select…" until it has a value.
- `FilterPill` — label, current value and a remove button; the value opens a
  popover with the options, their leave-one-out counts and an Apply button.
- `AddFilterPill` — dashed pill whose popover lists the filters not yet active.
- `Popover` — fixed panel placed under its anchor, closes on outside
  pointer-down, returns focus to the anchor when it goes away.
- `ModTable` — header with the select-all checkbox and the sortable columns,
  one `ModRow` per entry, the empty/loading line and the result count.
- `ModRow` — one catalog row with its actions, install plan, detail, file and
  conflict dialogs.
- `SelectionBar` — sits above the table while rows are selected: count, the
  applicable bulk actions, progress text, "Clear selection".
- `StatusBadge` — the badge for a row state, each with its own icon.

### Pure logic (`src/lib/`, unit-tested)

- `shellstate.ts` — the channel between the layout and the pages: stores for
  the sub-nav entries, the search-enabled flag, the game folder path and the
  mod rows the palette offers, plus the sub-nav selection signal. A
  subscription delivers the current value immediately and returns an
  unsubscribe function; every page calls it on destroy and resets what it
  published.
- `intents.ts` — the queued channel for requests that cross a page change:
  sync, update all, change folder, snapshot, launch a profile and reveal a
  mod row. At most one request per kind is pending and a newer one replaces
  it; the page that owns the action drains its kinds on mount and on every
  notification, so a request survives until its page is there.
- `operations.ts` — which operations run, kept outside the pages so that a page
  mounted later sees them too. "Update all", a bulk run and row operations
  exclude each other, except that two different rows may be changed at once; a
  catalog sync only excludes a second sync. Adopting, every mod operation of the
  Settings, Profiles and History pages, SPT changes, going back to setup and
  launching count as runs as well, and a page whose buttons wait for an operation
  of another one says so. It also tells the mounted page to
  reload once an operation has changed something.
- `fuzzy.ts` — the subsequence match behind the palette: a score that rewards
  a prefix, a word start and consecutive letters and penalises gaps, plus
  `rank`, which drops the non-matches, orders by score and truncates.
- `commands.ts` — the palette registry built from the current page, game
  folder, theme, profiles and mod rows: the four navigation entries, the
  game actions (sync, update all, snapshot, one launch per profile, change
  folder), clearing the filters, the theme toggle and one entry per mod.
- `palettekeys.ts` — what Ctrl+K/Cmd+K looks like, and the palette key
  handling: arrows wrap through the list, Enter runs, Escape closes, Tab is
  swallowed, plus clamping the highlight when the list shrinks.
- `rownav.ts` — the mod table key handling: the arrows move the focused row
  and stop at the ends, Enter opens the details, Space picks the row, `f`
  toggles the favorite and Escape gives up the focus. The focused row is kept
  as a mod id, so filtering and sorting keep it.
- `filterstate.ts` — the single source for search text, pills and quick tabs.
  It holds one `ModFilter` (chips, category, search, the SPT version the list
  is judged against), defaults to compatible-only against the installed
  version, survives route changes but not an app restart, and notifies
  subscribers only when the value really differs.
- `filterpills.ts` — the pill definitions (Compatibility, Category, Type,
  Fika, State, Featured), which pills are active for a filter, applying and
  removing a pill, the quick tabs, and which columns a tab shows. Every pill
  is a radio because chips are ANDed; the Compatibility pill shows the SPT
  version as its label when one is known. It offers the installed version
  first, then one option per installable release (`installableVersions` over
  the `list_spt_releases` answer, downloadable ones that need no
  new installation, newest first, the installed one left out), then "All versions"; a version option carries
  that version in the filter, which `ModsView` hands to `browse_catalog` so
  the backend judges the rows, the compatibility chip and the counts against
  it. An unreachable release source leaves the pill with the two options it
  always had — the Mods view never raises for it and stays usable offline.
- `popover.ts` — the key handling of a popover: Escape closes, Tab and
  Shift+Tab cycle through the focusable elements of the panel.
- `selection.ts` — toggle one row or all, the tri-state header checkbox,
  pruning a selection to the visible rows, the bulk actions a selection offers,
  and `runBulk`, which walks the names one at a time and records failures
  instead of aborting.

### Mods view behaviour

- `ModsView` mirrors `filterstate` into local state and writes changes back,
  publishes the visible rows for the command palette, and enables the top-bar
  search while it is mounted. It drives the tabs through `QuickTabs` alone and
  keeps the sub-nav store empty, clearing it on mount and on teardown, so a
  column published by a page visited earlier cannot leak onto the mod list.
- A filter change prunes the selection to the rows that stay visible, so a bulk
  action can never touch a mod the user cannot see.
- A row of a `local` entry -- a mod the player installed themselves -- is marked
  "Local" next to its name and carries no Forge affordance: no Install, no
  Update, no Details dialog and no "Open Forge page" (its `detail_url` is
  empty), while Disable/Enable, Remove and Files stay. Its SPT cell falls back
  to the `spt_range` of the installed mod, because that value comes from the
  git trailers and is real; Latest stays "—". `isCompatible` counts such an
  entry as compatible unconditionally: the "empty constraint counts as
  incompatible" rule exists to keep old hub imports out of the Forge list and
  has no bearing on a mod that is already installed, and without the exception
  the default Compatibility pill would hide it.
- `linkInstalled` (`modfilter.ts`) is the one link between rows and installed
  mods, for the row state, the filters, the mod type and every action: the Forge
  id decides, and the name links only a mod whose Forge id no row carries. A
  disabled mod therefore keeps its row even when its own name differs from the
  one on the Forge.
- A line above the list counts the mods with a suggested Forge link and opens the
  review (`LinkDialog`). It also opens once by itself after a setup that adopted mods,
  as soon as there are suggestions, which can be after the first catalog sync. The row
  menu of an installed mod links it by hand or removes its link (`UnlinkDialog`). The
  second half of a linked mod has no catalog row and is tagged "Linked".
- Bulk actions reuse the per-row RPCs `enable_mod`, `disable_mod` and
  `update_mod` sequentially; there is no multi-row RPC. Two mod operations at
  once would queue on the backend lock for minutes. Failures are collected and
  shown as one line above the table.
- Every operation keeps the game folder it was started in. Changing the folder
  neither redirects the rest of a run nor lets its result touch the new
  folder's rows, note or update count.
- `ModTable` owns the focused row, keeps it valid when the rows change and
  focuses it when the palette reveals a mod; `ModRow` carries the focus ring
  and applies the key handling of `rownav.ts` to its own actions.
- The Installed and Type columns only exist on the Installed and Updates tabs
  (`showsInstalledColumns`); on All, Favorites and New neither the header cell
  nor the row cells are rendered and `--mods-grid` loses both tracks. A sort by
  the `installed` key is dropped when the tab changes to one without the column
  (`sortForTab`), because its only control is that hidden header button;
  switching back starts unsorted.
- `ModTable` is a container-query container: at 1060px table width and below
  the Downloads, Updated and Type cells drop out of the header and the rows,
  and the shared `--mods-grid` template loses their tracks. The rules address
  the cells by class, so the positions the lean layout shifts cannot hide the
  wrong ones.
- `StatusReport` carries an additive `spt_version` field (empty string when
  unknown), filled locally by `resolve_spt_version`. The Mods page takes it
  from the status call it already makes and hands it to the Compatibility pill,
  which then reads "SPT <version>" instead of "Compatible".

**Deferred** (no data or demand for them yet): shadcn-svelte / Tailwind /
TanStack Table, loading skeletons, detail side panel (the detail dialog
covers it), pagination.

## Testing

**The pytest suite is the Rust-port specification** — tests are black-box,
behavior-focused; do not weaken them to make an implementation fit.

### Quality gates

```bash
uv run pytest                        # Python suite
uv run pytest --cov                  # with coverage gates (line & branch 100%)
uv run pyright                       # strict type checking on src + tests
uv run pylint src tests blackbox apptest  # strict linting (design limits to observed maxima)
uv run ty check                      # fast type check; pyright and ruff demand the annotations
uv run ruff check src tests blackbox apptest
uv run --group blackbox pytest blackbox -n auto  # black-box suite; --sptmod-binary=PATH picks the binary
uv run pytest apptest --app-package=X.deb  # packaged app's UI (needs Xvfb, WebKitWebDriver)
cd frontend && pnpm vitest run --coverage  # src/lib (gated at 100% coverage)
cd frontend && pnpm test:components --coverage  # components (measured coverage floor)
cargo build && cargo test            # Rust (needs sptmod on PATH or SPTMOD_CLI)
cd src-tauri && cargo llvm-cov       # Rust coverage - reported only, no enforced floor
```

### Suite sizes and coverage

- **Python:** 2137 passed, 1 skipped (measured 2026-09-09; nothing enforces the
  count, so re-measure rather than trusting it); `uv run pytest --cov` enforces 100%
  coverage (line and branch) on `src/sptmod` (coverage config in pyproject.toml).
  Run `uv run pytest` without --cov for development (no speed penalty, coverage
  excluded from default pytest addopts so single-file runs stay usable).
- **Frontend (`src/lib`):** 789 vitest tests in 26 files, run by `pnpm test` in a
  `node` environment (`vite.config.ts`); strict 100%
  statements/branches/functions/lines on `src/lib/**/*.ts` (minus `*.test.ts` and
  generated `api/types.ts`; v8 provider).
- **Frontend (components):** 264 vitest tests in 10 files under `frontend/tests/`,
  run by `pnpm test:components` against `vitest.components.config.ts` (happy-dom,
  `@testing-library/svelte`). Its thresholds over `src/routes/**/*.svelte` and
  `src/lib/components/**/*.svelte` are the measured floor of what these tests
  reach — statements 94.19, branches 76.68, functions 93.91, lines 93.17 — not a
  100% gate: raise them together with new tests, never round them up.
- **Rust (Tauri):** driver tests against stub scripts plus end-to-end tests against
  the real CLI. No coverage floor is
  enforced anywhere, so `cargo llvm-cov` reports a number nothing verifies. rpc.rs's
  `#[tauri::command] rpc()` glue is exercised only by `apptest/`, which
  `cargo llvm-cov` does not see; the rest of the uncovered lines in `cargo llvm-cov`
  are async resume points it cannot attribute plus the error path in
  `child.wait()`.
- The component suite mocks `src/lib/api/transport.ts` and nothing else, so the
  real client layer runs and every test pins the RPC name and payload the
  component actually sends. happy-dom rather than jsdom, because jsdom provides
  neither `matchMedia` nor `scrollIntoView`, both of which shipped components
  call. Known gap: `<select bind:value>` cannot be driven under happy-dom (Svelte
  reads the selection via `querySelector(':checked')`, which happy-dom answers
  with null), so the JSON branch of the settings export stays untested.

### Test details and fixtures

- Fixtures in `tests/conftest.py`: `fake_game_dir` (4.0 `SPT/` layout — the
  bulk of the suite), `fake_game_dir_runtime` (4.1 `SPT_Runtime/`), `clean_repo`,
  `install_commit`, `make_archive` (zip/7z; rar cannot be created — real samples
  in `tests/data/`, plus an encrypted zip).
- Fixtures in `tests/fixtures_launch.py`: `fake_launchable_dir` (4.1 layout +
  server/client stub scripts + launcher settings + profile with login
  credentials), `launchable_repo` (`fake_launchable_dir` initialized as a clean
  repository, for mod set launch tests), `mod_set_store` (a `modsets.json` path
  below `tmp_path`, passed as `store_path` so no test writes the real one),
  `fika_store` (the same for `fika.json`, passed as `fika_path`).
- Fixtures in `tests/fixtures_profile.py`: `make_profile` (a realistic profile
  document covering every residue category). Shared builders, imported directly:
  `tests/forge_json.py` (Forge API mock payloads), `tests/github_json.py` (SPT
  release payloads), `tests/pe_builder.py` (PE file assembly),
  `tests/launch_helpers.py` (the respx routes, progress capture and poll helper of
  the launch modules), `tests/fault_injection.py` (runs an operation in a child
  process and kills or hinders it at every step), `tests/game_sequences.py`
  (compares complete game folders and records what older versions did),
  `tests/forge_install_env.py` (seeded catalogs, dependency nodes and download mocks of the Forge install modules),
  `tests/profile_cleanup_corpus.py` (the content IDs and profile documents of the
  cleanup modules), `tests/spt_database.py` (a minimal SPT database) and
  `tests/spt_installation.py` (complete SPT installations and releases).
  The area fixture modules `tests/fixtures_forge.py`,
  `tests/fixtures_launch.py`, `tests/fixtures_profile.py`, `tests/fixtures_rpc.py`,
  `tests/fixtures_spt.py` are registered by `tests/conftest.py` through
  `pytest_plugins`. Fixture types: `tests/fixture_types.py` (Protocols for typed
  fixtures).
- Every test module, class, and function has a docstring stating setup, assertion,
  and reason. Tests are fully typed via fixture Protocols; NO suppression pragmas
  in src or tests (`type: ignore`, `noqa`, `pylint: disable`, `pragma: no cover`).
  Lint findings are resolved by refactoring; the only configured knobs are pylint
  design limits set to the exact observed maxima — among them
  `max-module-lines = 900`, set by `tests/test_services_update.py`, the longest
  module in the tree —
  `min-similarity-lines = 24` for the CatalogMod dataclass/schema mirror, and
  `[tool.pylint.imports] allow-any-import-level = ["libarchive"]`, because
  importing the bindings loads `libarchive.so` and the import therefore has to
  stay inside the 7z fallback.
- All Forge tests run against respx mocks shaped by docs/FORGE_API.md; the
  suite NEVER hits the network. Live verification happens manually against
  sp-mod.com (full pipeline verified 2026-09-02: sync 1862 mods, SAIN install
  with dependency commits, update flow).
- Launch tests: `tests/test_sptserver.py` (respx mocks: probe states, login
  true/false, zlib decode fallback), `tests/test_launch.py` (everything
  `launch_profile` refuses before starting anything, plus
  `tokenize_launch_settings`), `tests/test_launch_client.py` (black-box: the happy
  path, exact client argv/cwd/env, state file, launch log, launch lock),
  `tests/test_launch_status.py` (remembered state against the process table),
  `tests/test_launch_stop.py` (what `stop_game` closes and what it leaves alone),
  `tests/test_launch_watch.py` (watcher: client pid poll, server lifecycle,
  `started_by_sptmod` flag), `tests/test_launch_spt5_start.py` (an SPT 5.0 launch
  as a whole: refusals, the game files, the long first start, how far a game got),
  `tests/test_launch_bundles.py` (the mod files of the server, hostile lists and
  broken downloads), `tests/test_launch_client_files.py` (patching, clean-up and restore on their own),
  `tests/test_spt5_client_files.py` (the same across SPT changes, the official
  launcher and the return to the setup).
- Ownership and switch tests: `tests/test_sequences_take_out.py` (install, update,
  disable, enable and remove in sequence), `tests/test_sequences_settings.py`
  (edited settings), `tests/test_sequences_git_environment.py` (foreign git
  settings and a mod's own git files), `tests/test_faults_at_every_step.py` (every
  operation ends in the old or the new state), `tests/test_interrupted_folders.py`
  (leftover locks, parallel operations) and `tests/test_review_sequences.py` with
  `tests/test_review_second_look.py` (shared files, leftovers, recovery).
- Setup tests: `tests/test_introduction_setup.py` (setup and adoption on a modded
  installation), `tests/test_introduction_return.py` (the return),
  `tests/test_introduction_edges.py` (closed folders, links, foreign histories),
  `tests/test_introduction_faults.py` (both disturbed at every step) and
  `tests/test_introduction_review.py` (combinations, also random ones with fixed
  seeds). They share `tests/introduction.py` (the calls through `sptmod rpc`) and
  `tests/modded_installations.py` (the installations). Frontend:
  `setupscreen-adoption`, `mods-unmanaged` and `settings-restore` under
  `frontend/tests/`.
- Mod set tests: `tests/test_modsets_store.py` (the store file itself),
  `tests/test_modsets_plan.py` (the matching table), `tests/test_modsets_apply.py`
  (order, notices, propagated errors, progress), `tests/test_modsets_transfer.py`
  (export content, share code, import sources), `tests/test_launch_modset.py`
  (the bound set in a launch), `tests/test_rpc_modsets.py` (one round-trip per
  function and the three error envelopes). Frontend: `src/lib/modsets.test.ts`.
- Fika tests: `tests/test_fika_store.py` (the store file and the address rule),
  `tests/test_services_fika.py` (the three settings services against a respx
  host), `tests/test_services_fika_install.py` (the two slugs, the merged plan),
  `tests/test_launch_fika.py` (client-mode launch, progress, state file,
  `stop_game`), `tests/test_rpc_fika.py` (one round-trip per function plus the
  `FIKA_HOST_UNREACHABLE` and `INVALID_METADATA` envelopes). Frontend:
  `src/lib/fika.test.ts`.
- RPC tests: `tests/test_rpc_contract.py` (route-per-function, schema-parity,
  error-mapping), `tests/test_dump_openapi.py` (contract drift detection),
  `tests/test_rpc.py` (the NDJSON envelope and the error mapping) with the route
  round-trips in `tests/test_rpc_lifecycle.py`, `tests/test_rpc_catalog.py` and
  `tests/test_rpc_forge.py`.
  Rust: `src-tauri/tests/rpc_driver_tests.rs` (stub-script driven),
  `src-tauri/tests/rpc_e2e.rs` (the real CLI on a synthetic game folder; fails without one).
- Black-box suite: `blackbox/` has its own `pytest.ini`, so `uv run pytest` does
  not collect it. It runs an sptmod binary (`--sptmod-binary`, else
  `SPTMOD_BINARY`, else `sptmod` on PATH) against synthetic game folders, real
  git and a fake Forge and SPT release source on localhost, and checks exit
  status, the whole file tree and the mod list after each step. It must not
  import `sptmod` or anything from `tests/`: the Rust port has to run it
  unchanged. CI runs it against the source CLI and against the frozen sidecar.
  Its games have the layouts of SPT 4.0, 4.1 and 5.0; the last one as it is after the
  first start (`blackbox/test_spt5.py` holds what only SPT 5 has).
  A scenario for an open bug is a strict xfail naming its bead
  (`blackbox/known_bugs.py`); whoever fixes the bug removes the marker.
  Two scenarios run stubs under SPT's real process names for a few seconds, so a
  `uv run pytest` on the same machine at that moment can see a running server.
- Desktop app test: `apptest/` unpacks the built Debian package and drives its
  window through WebKitWebDriver under Xvfb, down to the bundled sidecar and the
  fake Forge of `blackbox/`.
- SPT release tests: `tests/test_sptrelease_client.py` (respx mocks shaped by
  `tests/github_json.py`: assets present/absent, `v`-prefixed tags, names without a
  build, error statuses, malformed bodies, the rate-limit refusal with and without a readable reset, and a 403
  without those headers keeping its wording), `tests/test_services_spt_releases.py` (beside the list itself: the
  stored listing sparing the sources a second read, `refresh=True` replacing it, a failed refresh keeping it with a
  notice, a first-ever failure leaving the installed version and the build on show, a listing stored per set of
  source URLs, and a damaged or unwritable store behaving as none),
  `_apply.py`, `_refusals.py` and `_revert.py` (list/apply/undo, include and
  exclude set, stale deletion, build check, re-apply without a commit),
  `tests/test_spt_release_check.py` (incomplete releases),
  `tests/test_spt_release_mirrors.py` (releases on SPT's mirrors, checksums, continued downloads),
  `tests/test_spt_mirror_files.py` (any file of the mirrors, repair of single chunks),
  `tests/test_spt_undo_targets.py`, `tests/test_spt_undo_refusals.py` and
  `tests/test_spt_second_look.py` (what an undo takes back and refuses),
  `tests/test_cli_spt.py` (`sptmod spt
  list|update|downgrade`, confirmation, direction refusal, exit codes, `--refresh`, and the refusal of a version
  change while no listing can judge it),
  `tests/test_services_spt_compatibility.py` (the three `check_spt_compatibility`
  verdicts — a mod with a version for the wanted release, one with none, one the
  mod list cannot judge — and the `apply_spt_release` guard that refuses over
  them, including the two cases where the check could not be performed) and
  `tests/test_cli_spt_compatibility.py` (`sptmod spt update` and `spt downgrade`
  refusing with the mods named and exit code 22, and going through with
  `--allow-incompatible-mods`). The BCJ2
  fallback runs against the committed `tests/data/bcj2-mod.7z` and
  `tests/data/bcj2-traversal.7z` — no Python writer can produce that filter.
- Download cache tests: `tests/test_forge_cache.py` (cache layout, claim/keep/release,
  LRU/part sweep, env cap), `tests/test_forge_download_cache.py` (respx mocks:
  hit/miss, resume 206/200, interruption, size mismatch, sweep).
- Guards worth knowing before "simple" changes: route-per-function,
  dataclass↔schema parity, exact whitelist behavior, trailer roundtrips.

## Environment variables

| Variable | Effect |
|---|---|
| `SPTMOD_FORGE_URL` | Forge API base URL (mirrors/testing) |
| `SPTMOD_SPT_RELEASE_URL` | SPT release list endpoint (mirrors/testing); keys its own stored listing. SPT's mirrors are then not asked |
| `SPTMOD_SPT_MIRROR_URL` | replaces SPT's mirror hosts with one: the address `release.json` lies below, e.g. `http://localhost:8000`; plain `http` download addresses are accepted then |
| `SPTMOD_CLI` | path to `sptmod` binary (Tauri RPC driver); wins over the bundled sidecar |
| `SPTMOD_DOWNLOAD_CACHE_MAX_GB` | cap for the download cache (default 20, fractional allowed, non-finite/invalid/≤0 falls back) |
| `SPTMOD_PROCESS_SCAN` | `off` switches both scans of the process table for SPT off; inherited by children |
| `SPTMOD_BINARY` | `blackbox/` only; the binary under test |
| `SPTMOD_APP_PACKAGE` | `apptest/` only; the Debian package under test |
| `XDG_CONFIG_HOME` | relocates the catalog cache (platformdirs) |
| `XDG_CACHE_HOME` | relocates the staging dir, the download and thumbnail caches and the stored SPT release listing (platformdirs) |

## Known limitations / open points

- Stage 2 (Rust core) not started; the pytest suite is its spec.
- Installing does not extract client-DLL metadata (version/GUID) from assemblies
  (by design); only adoption reads the version resource. `--file` installs without metadata are versionless unless
  `--version` is given (CLI prints a hint).
- `.rar` creation is untestable (extraction works via bsdtar).
- SPT keeps a download only for the newest patch a line reached before its
  repository stopped publishing it (4 of the 86 merged releases carry an asset),
  so downgrading by download is effectively dead — the history undo is the real
  downgrade path, and the UI greys out what cannot be fetched.
- The release list is assembled from two GitHub repositories (`SP-Tushonka/build`
  for 4.1.3 and newer, the archived `sp-tarkov/build` for 4.1.2 and older). The
  last listing is stored and has no expiry; fetching a new one spends two requests
  of the 60-requests-per-hour anonymous budget.
- sp-mod.com deviates from the old forge source in category/license/
  dependency-embed shapes — the client parses the LIVE shapes (with
  tolerant fallbacks); resolve uses `/mods/dependencies`, which matches.
- Profile cleanup has no user-facing restore path: a cleaned profile can be
  recovered via git History (revert the snapshot commit manually) or from the
  SPT-side backup copy if the server hasn't rotated it past its `maxBackups`
  limit. A `restore_profile` service is a follow-up candidate.
- String residues (ids the cleanup cannot attribute) stay in place after a
  cleanup. They are reported in `cleanup.untouched` and may indicate issues
  with the db file collection or be unrelated id references (skill names,
  locale keys, mod paths).
- Game launch on Windows is untested (Linux build verified; the Proton client
  is detected by truncated name and by the program of its command line, both
  verified against a live Proton launch).
- Pre-launch cleanup and patching (which the official launcher does) are out of
  scope for SPT 4; sptmod starts that game as-is.
- SPT 5.0 was never started through sptmod with a real game; patching was only
  tested with synthetic files.
- Fika client mode assumes the game needs nothing but the host's `BackendUrl`;
  not verified against a live Fika session.
