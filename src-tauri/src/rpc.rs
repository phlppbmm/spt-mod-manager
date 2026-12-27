use serde::{Deserialize, Serialize};
use serde_json::Value;
use tauri::{AppHandle, Emitter, Manager};

use crate::driver;

pub const FUNCTIONS: [&str; 70] = [
    "list_directories",
    "locate_directory",
    "init_game_dir",
    "set_spt_version",
    "install_from_archive",
    "list_mods",
    "mod_files",
    "remove_mod",
    "list_profiles",
    "check_profiles",
    "plan_profile_cleanup",
    "clean_profile",
    "history",
    "sync_catalog",
    "search_catalog",
    "browse_catalog",
    "disable_mod",
    "enable_mod",
    "adopt_mod",
    "suggest_links",
    "link_mods",
    "unlink_mod",
    "status",
    "snapshot",
    "export_mods",
    "import_list",
    "clear_catalog_cache",
    "get_mod_details",
    "get_thumbnails",
    "plan_mod_install",
    "install_mod",
    "check_updates",
    "update_mod",
    "list_favorites",
    "set_favorite",
    "list_mod_sets",
    "save_mod_set",
    "delete_mod_set",
    "rename_mod_set",
    "export_mod_set",
    "import_mod_set",
    "bind_profile_set",
    "plan_mod_set",
    "apply_mod_set",
    "add_local_source",
    "list_local_sources",
    "remove_local_source",
    "install_local_source",
    "launch_profile",
    "launch_status",
    "stop_game",
    "list_spt_releases",
    "check_spt_compatibility",
    "apply_spt_release",
    "plan_spt_undo",
    "revert_spt_update",
    "plan_restore_setup",
    "restore_setup",
    "get_fika_settings",
    "set_fika_settings",
    "list_host_profiles",
    "plan_fika_install",
    "find_live_clients",
    "list_installable_releases",
    "plan_new_installation",
    "create_new_installation",
    "cancel_new_installation",
    "plan_move",
    "apply_move",
    "list_waiting_mods",
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RpcError {
    pub error: String,
    pub code: String,
    #[serde(default = "empty_details")]
    pub details: Value,
}

impl RpcError {
    pub fn new(error: impl Into<String>, code: &str) -> Self {
        Self {
            error: error.into(),
            code: code.to_string(),
            details: empty_details(),
        }
    }
}

fn empty_details() -> Value {
    Value::Object(serde_json::Map::new())
}

#[tauri::command]
pub async fn rpc(app: AppHandle, name: String, payload: Value) -> Result<Value, RpcError> {
    if !FUNCTIONS.contains(&name.as_str()) {
        return Err(RpcError::new(
            format!("unknown function: {name}"),
            "unknown_function",
        ));
    }
    let resource_dir = app.path().resource_dir().ok();
    let binary = driver::binary_path(resource_dir.as_deref());
    driver::call(&binary, &name, &payload, move |event| {
        let _ = app.emit("progress", event);
    })
    .await
}
