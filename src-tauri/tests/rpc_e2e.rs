//! End-to-end tests of `driver::call` against the real `sptmod` CLI.
//!
//! Setup: the CLI is the one the app itself would pick in a debug build,
//! `SPTMOD_CLI` or else `sptmod` on `PATH`. Every test builds its own game
//! folder and mod archive in a temporary directory. Reason: the stub scripts of
//! `rpc_driver_tests.rs` pin how the driver reads the protocol, and only the
//! real CLI shows that it still speaks that protocol.
//!
//! Nothing here is skipped: without a working CLI every test fails.

use std::collections::BTreeMap;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

use serde_json::{json, Value};
use tempfile::TempDir;
use zip::write::SimpleFileOptions;

use sptmod_desktop_lib::driver::{self, ProgressEvent};
use sptmod_desktop_lib::rpc::RpcError;

const MOD_NAME: &str = "Synthetic Mod";
const MOD_VERSION: &str = "1.4.7";
const CLIENT_FILE: &str = "BepInEx/plugins/SyntheticMod.dll";

/// Only reached when the CLI hangs; the calls themselves take well under a second.
const CALL_DEADLINE: Duration = Duration::from_secs(120);

/// One supported game folder layout and an SPT version that uses it.
struct Layout {
    runtime_dir: &'static str,
    spt_version: &'static str,
}

const SPT_4_1: Layout = Layout {
    runtime_dir: "SPT_Runtime",
    spt_version: "4.1.0",
};

const SPT_4_0: Layout = Layout {
    runtime_dir: "SPT",
    spt_version: "4.0.3",
};

/// A temporary directory with a game folder, a home directory and a launcher
/// that starts the real CLI in an environment holding nothing else.
struct Sandbox {
    root: TempDir,
    layout: Layout,
}

impl Sandbox {
    fn new(layout: Layout) -> Self {
        let sandbox = Self {
            root: tempfile::tempdir().expect("create the sandbox"),
            layout,
        };
        fs::create_dir(sandbox.root.path().join("home")).expect("create the home directory");
        write_launcher(&sandbox.launcher(), &sandbox.root.path().join("home"));

        let runtime = sandbox.layout.runtime_dir;
        for (file, content) in [
            (
                format!("{runtime}/user/profiles/abc.json"),
                r#"{"Inventory": {"items": []}, "TradersInfo": {}, "Quests": []}"#,
            ),
            (format!("{runtime}/user/logs/server.log"), "a log line\n"),
            ("BepInEx/config/BepInEx.cfg".to_string(), "[Logging]\n"),
            ("BepInEx/plugins/spt/spt-core.dll".to_string(), "spt"),
            ("EscapeFromTarkov_Data/data.bin".to_string(), "game data"),
        ] {
            let path = sandbox.game_dir().join(file);
            fs::create_dir_all(path.parent().expect("parent directory")).expect("create directory");
            fs::write(path, content).expect("write game file");
        }
        sandbox
    }

    fn launcher(&self) -> PathBuf {
        self.root.path().join("sptmod-isolated")
    }

    fn game_dir(&self) -> PathBuf {
        self.root.path().join("game")
    }

    fn server_file(&self) -> String {
        format!(
            "{}/user/mods/synthetic-mod/package.json",
            self.layout.runtime_dir
        )
    }

    /// What the synthetic mod puts into the game folder.
    fn mod_files(&self) -> BTreeMap<String, Vec<u8>> {
        let package = json!({
            "name": MOD_NAME,
            "version": MOD_VERSION,
            "author": "Ada",
            "sptVersion": format!("~{}", self.layout.spt_version),
        });
        BTreeMap::from([
            (self.server_file(), package.to_string().into_bytes()),
            (CLIENT_FILE.to_string(), b"synthetic plugin".to_vec()),
        ])
    }

    /// Writes the synthetic mod as a zip archive and returns its path.
    fn mod_archive(&self) -> PathBuf {
        let path = self.root.path().join("synthetic-mod.zip");
        let mut archive = zip::ZipWriter::new(fs::File::create(&path).expect("create archive"));
        let stored =
            SimpleFileOptions::default().compression_method(zip::CompressionMethod::Stored);
        for (name, content) in self.mod_files() {
            archive.start_file(name, stored).expect("add archive entry");
            archive.write_all(&content).expect("write archive entry");
        }
        archive.finish().expect("finish archive");
        path
    }

    /// Every file of the game folder with its content, without the CLI's own bookkeeping.
    fn files(&self) -> BTreeMap<String, Vec<u8>> {
        let mut files = BTreeMap::new();
        collect_files(&self.game_dir(), &self.game_dir(), &mut files);
        files
    }

    /// Calls the CLI through the driver, handing every progress event to `progress`.
    async fn call_with_progress(
        &self,
        name: &str,
        payload: Value,
        progress: impl FnMut(ProgressEvent),
    ) -> Result<Value, RpcError> {
        let launcher = self.launcher();
        let call = driver::call(&launcher, name, &payload, progress);
        tokio::time::timeout(CALL_DEADLINE, call)
            .await
            .unwrap_or_else(|_| panic!("{name} did not finish within {CALL_DEADLINE:?}"))
    }

    async fn call(&self, name: &str, payload: Value) -> Result<Value, RpcError> {
        self.call_with_progress(name, payload, |_| {}).await
    }

    /// Calls the CLI and fails the test unless the call succeeds.
    async fn expect_ok(&self, name: &str, payload: Value) -> Value {
        self.call(name, payload)
            .await
            .unwrap_or_else(|error| panic!("{name} failed: {error:?}"))
    }

    async fn init(&self) {
        let payload = json!({"path": self.game_dir(), "spt_version": self.layout.spt_version});
        let result = self.expect_ok("init_game_dir", payload).await;
        assert_eq!(result["spt_version"], self.layout.spt_version);
    }

    /// Asserts that the folder has no change the CLI would report as pending.
    async fn assert_nothing_pending(&self) {
        let status = self
            .expect_ok("status", json!({"path": self.game_dir()}))
            .await;
        assert_eq!(
            status,
            json!({
                "spt_version": self.layout.spt_version,
                "modified_profiles": [],
                "modified_configs": [],
                "modified_mod_settings": [],
                "manual_mods": [],
                "game_files_changed": [],
                "other_modified": [],
                "other_untracked": [],
            })
        );
    }

    /// The name, version, type and state of every listed mod.
    async fn listed_mods(&self) -> Vec<Value> {
        let listed = self
            .expect_ok("list_mods", json!({"path": self.game_dir()}))
            .await;
        listed
            .as_array()
            .expect("list_mods returns an array")
            .iter()
            .map(|item| {
                json!([
                    item["name"],
                    item["version"],
                    item["mod_type"],
                    item["state"]
                ])
            })
            .collect()
    }
}

fn installed_mod() -> Value {
    json!([MOD_NAME, MOD_VERSION, "hybrid", "installed"])
}

/// Writes a script that replaces itself with the real CLI in a clean environment.
///
/// The test process never changes its own environment, so parallel tests cannot
/// see each other's settings. `env -i` drops every inherited variable; the Forge
/// and the SPT release source point at a closed local port. A `sh` child writes
/// the file, because a write handle open in this process could leak into a child
/// another test is starting, and the script would then fail with "text file busy".
fn write_launcher(path: &Path, home: &Path) {
    let cli = driver::binary_path(None);
    let search_path = std::env::var("PATH").expect("PATH is set");
    let home_text = home.to_str().expect("UTF-8 home directory");
    let mut arguments = vec![format!("PATH={search_path}"), format!("HOME={home_text}")];
    for (variable, directory) in [
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"),
        ("XDG_RUNTIME_DIR", "runtime"),
    ] {
        arguments.push(format!("{variable}={home_text}/{directory}"));
    }
    for setting in [
        "GIT_CONFIG_NOSYSTEM=1",
        "SPTMOD_PROCESS_SCAN=off",
        "SPTMOD_FORGE_URL=http://127.0.0.1:1",
        "SPTMOD_SPT_RELEASE_URL=http://127.0.0.1:1",
        "HTTP_PROXY=http://127.0.0.1:1",
        "HTTPS_PROXY=http://127.0.0.1:1",
        "ALL_PROXY=http://127.0.0.1:1",
        "NO_PROXY=127.0.0.1,localhost",
    ] {
        arguments.push(setting.to_string());
    }
    arguments.push(cli.to_str().expect("UTF-8 CLI path").to_string());
    let quoted: Vec<String> = arguments.iter().map(|text| shell_quoted(text)).collect();
    let script = format!("#!/bin/sh\nexec env -i {} \"$@\"\n", quoted.join(" "));

    let mut writer = Command::new("sh")
        .args(["-c", r#"cat > "$1" && chmod 755 "$1""#, "sh"])
        .arg(path)
        .stdin(Stdio::piped())
        .spawn()
        .expect("start sh");
    writer
        .stdin
        .take()
        .expect("stdin of sh")
        .write_all(script.as_bytes())
        .expect("send the launcher script");
    assert!(writer.wait().expect("wait for sh").success());
}

fn shell_quoted(text: &str) -> String {
    format!("'{}'", text.replace('\'', r"'\''"))
}

fn collect_files(root: &Path, directory: &Path, files: &mut BTreeMap<String, Vec<u8>>) {
    for entry in fs::read_dir(directory).expect("read directory") {
        let path = entry.expect("read directory entry").path();
        let relative = path.strip_prefix(root).expect("path below the game folder");
        let name = relative.to_str().expect("UTF-8 path").to_string();
        if name == ".git" || name == ".gitignore" || name.starts_with(".sptmod-") {
            continue;
        }
        if path.is_dir() {
            collect_files(root, &path, files);
        } else {
            files.insert(name, fs::read(&path).expect("read game file"));
        }
    }
}

/// Installs the synthetic mod into a fresh folder of `layout` and removes it
/// again, checking the files, the mod list and the status after each step.
async fn install_and_remove(layout: Layout) {
    let sandbox = Sandbox::new(layout);
    let clean = sandbox.files();
    sandbox.init().await;
    assert_eq!(sandbox.files(), clean);
    assert_eq!(sandbox.listed_mods().await, Vec::<Value>::new());

    let mut events = Vec::new();
    let payload = json!({
        "path": sandbox.game_dir(),
        "archive": sandbox.mod_archive(),
        "operation_id": "install-47",
    });
    let installed = sandbox
        .call_with_progress("install_from_archive", payload, |event| events.push(event))
        .await
        .unwrap_or_else(|error| panic!("install_from_archive failed: {error:?}"));

    assert_eq!(installed["operation_id"], "install-47");
    assert_eq!(installed["mod"]["name"], MOD_NAME);
    assert_eq!(installed["warnings"], json!([]));
    assert!(events.len() > 2, "too few progress events: {events:?}");
    assert!(events
        .iter()
        .all(|event| event.operation_id == "install-47"));
    assert!(events.iter().all(|event| !event.step.is_empty()));
    let percents: Vec<i64> = events.iter().map(|event| event.percent).collect();
    assert!(percents.is_sorted(), "progress goes back: {percents:?}");
    assert_eq!(percents.last(), Some(&100));
    let mut with_mod = clean.clone();
    with_mod.extend(sandbox.mod_files());
    assert_eq!(sandbox.files(), with_mod);
    assert_eq!(sandbox.listed_mods().await, [installed_mod()]);
    sandbox.assert_nothing_pending().await;

    let removed = sandbox
        .expect_ok(
            "remove_mod",
            json!({"path": sandbox.game_dir(), "name": MOD_NAME}),
        )
        .await;
    assert_eq!(removed["name"], MOD_NAME);
    assert_eq!(sandbox.files(), clean);
    assert_eq!(sandbox.listed_mods().await, Vec::<Value>::new());
    sandbox.assert_nothing_pending().await;
}

/// Setup: a game folder with `SPT_Runtime/`. Asserts the whole install and
/// remove cycle. Reason: this is the layout of SPT 4.1 and newer.
#[tokio::test]
async fn installs_and_removes_a_mod_in_an_spt_4_1_folder() {
    install_and_remove(SPT_4_1).await;
}

/// Setup: a game folder with `SPT/`. Asserts the whole install and remove
/// cycle. Reason: SPT 4.0 keeps its mods below a different directory.
#[tokio::test]
async fn installs_and_removes_a_mod_in_an_spt_4_0_folder() {
    install_and_remove(SPT_4_0).await;
}

/// Setup: the test holds the lock of the game folder and lets go of it only
/// when the CLI reports that it is waiting. Asserts that the install then
/// finishes. Reason: progress held back until the call ends would never release
/// the lock, so finishing proves that events arrive while the CLI is working.
#[tokio::test]
async fn progress_arrives_while_the_cli_is_still_working() {
    let sandbox = Sandbox::new(SPT_4_1);
    sandbox.init().await;
    let lock_path = sandbox.game_dir().join(".sptmod-lock");
    fs::write(&lock_path, r#"{"operation": "a test holding the folder"}"#).expect("name holder");
    let lock = fs::File::open(&lock_path).expect("open the lock file");
    lock.try_lock().expect("take the lock");

    let mut held = Some(lock);
    let mut waiting = Vec::new();
    let payload = json!({
        "path": sandbox.game_dir(),
        "archive": sandbox.mod_archive(),
        "operation_id": "waiting-53",
    });
    sandbox
        .call_with_progress("install_from_archive", payload, |event| {
            if event.message.contains("a test holding the folder") {
                waiting.push(event.operation_id);
                held = None;
            }
        })
        .await
        .unwrap_or_else(|error| panic!("install_from_archive failed: {error:?}"));

    assert_eq!(waiting, ["waiting-53"]);
    assert_eq!(sandbox.listed_mods().await, [installed_mod()]);
}

/// Setup: requests the CLI has to refuse, before and after the folder is set
/// up. Asserts the code of each error and that its details name no conflict.
/// Reason: the frontend decides by the code what to offer the user.
#[tokio::test]
async fn refused_requests_arrive_with_their_error_code() {
    let sandbox = Sandbox::new(SPT_4_1);
    let game = sandbox.game_dir();
    let not_a_game = sandbox.root.path().join("home");
    let missing_archive = sandbox.root.path().join("missing.zip");

    let version_unknown = ("init_game_dir", json!({"path": game}));
    expect_refusal(&sandbox, version_unknown, "SPT_VERSION_UNKNOWN").await;
    sandbox.init().await;
    let before = sandbox.files();

    for (request, code) in [
        (
            ("init_game_dir", json!({"path": not_a_game})),
            "NOT_A_GAME_DIR",
        ),
        (
            (
                "init_game_dir",
                json!({"path": game, "spt_version": "4.1.0"}),
            ),
            "ALREADY_INITIALIZED",
        ),
        (
            ("remove_mod", json!({"path": game, "name": "Absent"})),
            "MOD_NOT_FOUND",
        ),
        (
            (
                "install_from_archive",
                json!({"path": game, "archive": missing_archive}),
            ),
            "ARCHIVE_ERROR",
        ),
        (("remove_mod", json!({"path": game})), "VALIDATION_ERROR"),
        (("no_such_function", json!({})), "VALIDATION_ERROR"),
    ] {
        expect_refusal(&sandbox, request, code).await;
    }
    assert_eq!(sandbox.files(), before);
    assert_eq!(sandbox.listed_mods().await, Vec::<Value>::new());
}

async fn expect_refusal(sandbox: &Sandbox, request: (&str, Value), code: &str) {
    let (name, payload) = request;
    let error = match sandbox.call(name, payload).await {
        Ok(result) => panic!("{name} should fail with {code}, returned {result}"),
        Err(error) => error,
    };
    assert_eq!(error.code, code, "{name}: {}", error.error);
    assert_ne!(error.error, "", "{name} gives no message");
    assert_eq!(error.details["conflicts"], json!([]), "{name}");
}

/// Setup: the installed mod's archive is installed again under another name.
/// Asserts the `CONFLICT` details name both files and their owner, and that the
/// folder and the mod list stay as they were. Reason: the frontend lists these
/// conflicts, and a refused install must change nothing.
#[tokio::test]
async fn a_conflicting_install_reports_each_file_and_its_owner() {
    let sandbox = Sandbox::new(SPT_4_1);
    sandbox.init().await;
    let archive = sandbox.mod_archive();
    let payload = json!({"path": sandbox.game_dir(), "archive": archive});
    sandbox.expect_ok("install_from_archive", payload).await;
    let before = sandbox.files();

    let payload = json!({"path": sandbox.game_dir(), "archive": archive, "name_override": "Rival"});
    let error = sandbox
        .call("install_from_archive", payload)
        .await
        .expect_err("the second install conflicts");

    assert_eq!(error.code, "CONFLICT", "{}", error.error);
    let conflicts: Vec<Value> = error.details["conflicts"]
        .as_array()
        .expect("conflicts are an array")
        .iter()
        .map(|item| json!([item["kind"], item["severity"], item["path"], item["mod"]]))
        .collect();
    assert_eq!(
        conflicts,
        [
            json!(["tracked-file", "error", sandbox.server_file(), MOD_NAME]),
            json!(["tracked-file", "error", CLIENT_FILE, MOD_NAME]),
        ]
    );
    assert_eq!(sandbox.files(), before);
    assert_eq!(sandbox.listed_mods().await, [installed_mod()]);
    sandbox.assert_nothing_pending().await;
}
