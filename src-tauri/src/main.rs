//! LocalBotz desktop shell (Tauri).
//!
//! Responsibilities of the Rust shell in milestone 2:
//!  - spawn the Python sidecar (agent runtime / license / keychain / SQLite)
//!    and hand the frontend its localhost URL + a random per-launch token;
//!  - own the `localbotz://` deep link: `localbotz://activate?code=...`
//!    is emitted to the frontend as a `localbotz-activate` event;
//!  - kill the sidecar again when the app exits.
//!
//! The sidecar is a plain Python script in dev (`../sidecar/`), and a
//! packaged `localbotz_sidecar` binary next to the app in a release build
//! (built by scripts/build-sidecar.sh, declared in tauri.conf.json
//! `bundle.externalBin`). The bundle's `resources/` dir (skill packs,
//! THIRD_PARTY_LICENSES) is passed to the sidecar in
//! LOCALBOTZ_RESOURCE_DIR so it can find the shipped skill packs.
//! All AI work, data and secrets stay on the PC; the only network the
//! app makes to the VPS is activation / heartbeat / license status.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::Serialize;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::path::PathBuf;
use std::process::{Child, Command};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri::{Emitter, Manager, RunEvent};
use tauri_plugin_deep_link::DeepLinkExt;
use tauri_plugin_shell::process::CommandChild;
use tauri_plugin_shell::ShellExt;

const SIDECAR_DEFAULT_PORT: u16 = 18721;
/// Creator Hub (merged provider engine, hub/server.js) port.
const HUB_DEFAULT_PORT: u16 = 18722;

#[derive(Serialize, Clone)]
struct SidecarInfo {
    url: String,
    token: String,
    available: bool,
    /// Where the sidecar/shell logs live, for support messages.
    log_path: String,
    /// Plain-words startup problem, empty when healthy.
    error: String,
}

/// The running sidecar, however it was launched.
enum SidecarChild {
    /// Dev fallback: `python3 sidecar/localbotz_sidecar.py`.
    Std(Child),
    /// Packaged build: the `localbotz_sidecar` external binary,
    /// spawned through the shell plugin.
    Shell(CommandChild),
}

impl SidecarChild {
    fn kill(self) {
        match self {
            SidecarChild::Std(mut child) => {
                let _ = child.kill();
                let _ = child.wait();
            }
            SidecarChild::Shell(child) => {
                let _ = child.kill();
            }
        }
    }
}

struct AppState {
    sidecar: Mutex<Option<SidecarChild>>,
    sidecar_info: Mutex<SidecarInfo>,
    hub: Mutex<Option<Child>>,
    hub_info: Mutex<SidecarInfo>,
}

#[tauri::command]
fn get_sidecar_info(state: tauri::State<'_, AppState>) -> SidecarInfo {
    state.sidecar_info.lock().unwrap().clone()
}

#[tauri::command]
fn get_hub_info(state: tauri::State<'_, AppState>) -> SidecarInfo {
    state.hub_info.lock().unwrap().clone()
}

fn random_token() -> String {
    let mut buf = [0u8; 32];
    getrandom::fill(&mut buf).expect("random token");
    buf.iter().map(|b| format!("{:02x}", b)).collect()
}

fn hub_port() -> u16 {
    std::env::var("LOCALBOTZ_HUB_PORT")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(HUB_DEFAULT_PORT)
}

/// Find the Node runtime for the hub: LOCALBOTZ_NODE override, then
/// the bundled runtime shipped as a Tauri resource (`node-runtime/`,
/// fetched by the Windows build — see BUILD_EXE.md), then `node` on
/// PATH (dev). Returns a command name/path to spawn.
fn find_node(app: &tauri::App) -> PathBuf {
    if let Ok(v) = std::env::var("LOCALBOTZ_NODE") {
        if !v.trim().is_empty() {
            return PathBuf::from(v);
        }
    }
    let exe_name = if cfg!(windows) { "node.exe" } else { "node" };
    let mut candidates: Vec<PathBuf> = vec![];
    if let Ok(dir) = app.path().resource_dir() {
        candidates.push(dir.join("node-runtime").join(exe_name));
        candidates.push(dir.join("_up_/node-runtime").join(exe_name));
        candidates.push(dir.join(exe_name));
    }
    if let Some(dir) = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
    {
        candidates.push(dir.join("node-runtime").join(exe_name));
        candidates.push(dir.join(exe_name));
    }
    candidates
        .into_iter()
        .find(|c| c.exists())
        .unwrap_or_else(|| PathBuf::from("node"))
}

/// On Windows, keep child console windows (node.exe, sidecar) hidden.
fn no_console_window(cmd: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    #[cfg(not(windows))]
    {
        let _ = cmd;
    }
}

/// Find hub/server.js: bundle resources first, then the project tree
/// (dev). The hub is zero-dependency Node >= 18; the packaged build
/// ships a Node runtime in `node-runtime/` resources (BUILD_EXE.md).
fn find_hub_server(app: &tauri::App) -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = vec![];
    if let Ok(dir) = app.path().resource_dir() {
        candidates.push(dir.join("hub/server.js"));
        candidates.push(dir.join("_up_/hub/server.js"));
    }
    if let Some(dir) = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
    {
        candidates.push(dir.join("hub/server.js"));
        candidates.push(dir.join("../hub/server.js"));
        candidates.push(dir.join("../../hub/server.js"));
    }
    candidates.push(PathBuf::from("hub/server.js"));
    candidates.push(PathBuf::from("../hub/server.js"));
    candidates.into_iter().find(|c| c.exists())
}

fn sidecar_port() -> u16 {
    std::env::var("LOCALBOTZ_SIDECAR_PORT")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(SIDECAR_DEFAULT_PORT)
}

/// The bundle's resource dir: where the shipped `skills/` packs and
/// THIRD_PARTY_LICENSES live. Tauri places parent-relative resources
/// (declared as `../skills` in tauri.conf.json) under a `_up_/` folder
/// in the bundle, so check that layout too. Returns None in dev (no
/// bundle resources), where the sidecar falls back to `<repo>/skills/`.
fn effective_resource_dir(app: &tauri::App) -> Option<PathBuf> {
    let dir = app.path().resource_dir().ok()?;
    if dir.join("skills").is_dir() {
        return Some(dir);
    }
    let up = dir.join("_up_");
    if up.join("skills").is_dir() {
        return Some(up);
    }
    None
}

/// Find the sidecar: packaged binary next to the exe, or the Python
/// script in the project tree (dev).
fn find_sidecar() -> Option<(PathBuf, Vec<String>)> {
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()));
    let mut candidates: Vec<PathBuf> = vec![];
    if let Some(dir) = &exe_dir {
        candidates.push(dir.join("localbotz_sidecar"));
        candidates.push(dir.join("localbotz_sidecar.exe"));
        candidates.push(dir.join("../sidecar/localbotz_sidecar.py"));
        candidates.push(dir.join("../../sidecar/localbotz_sidecar.py"));
    }
    candidates.push(PathBuf::from("sidecar/localbotz_sidecar.py"));
    candidates.push(PathBuf::from("../sidecar/localbotz_sidecar.py"));
    for c in candidates {
        if c.exists() {
            if c.extension().is_some_and(|e| e == "py") {
                return Some((c, vec!["python3".to_string()]));
            }
            return Some((c, vec![]));
        }
    }
    None
}

/// First free loopback port at or after `preferred`. A stale
/// sidecar from a previous run (or another app) holding 18721 used
/// to make the new sidecar crash on bind while health checks hit
/// the old process with the wrong token.
fn free_port(preferred: u16) -> u16 {
    for port in preferred..preferred.saturating_add(50) {
        if std::net::TcpListener::bind(("127.0.0.1", port)).is_ok() {
            return port;
        }
    }
    preferred
}

/// Append a line to the shell log next to the sidecar log, so a
/// packaged-build startup failure leaves evidence on disk (the
/// windowed build has no console for eprintln!).
fn shell_log(app: &tauri::App, msg: &str) {
    eprintln!("{msg}");
    if let Ok(dir) = app.path().app_data_dir() {
        let logs = dir.join("logs");
        let _ = std::fs::create_dir_all(&logs);
        if let Ok(mut f) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(logs.join("shell.log"))
        {
            let _ = writeln!(f, "{msg}");
        }
    }
}

fn wait_for_health(port: u16, timeout: Duration) -> bool {
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if let Ok(mut stream) = TcpStream::connect(("127.0.0.1", port)) {
            let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
            let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
            if stream
                .write_all(b"GET /health HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
                .is_ok()
            {
                let mut buf = [0u8; 256];
                if let Ok(n) = stream.read(&mut buf) {
                    let text = String::from_utf8_lossy(&buf[..n]);
                    if text.contains("200") {
                        return true;
                    }
                }
            }
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    false
}

fn main() {
    let port = if std::env::var("LOCALBOTZ_SIDECAR_PORT").is_ok() {
        sidecar_port()
    } else {
        free_port(sidecar_port())
    };
    let token = random_token();
    let url = format!("http://127.0.0.1:{}", port);

    let hub_port_value = if std::env::var("LOCALBOTZ_HUB_PORT").is_ok() {
        hub_port()
    } else {
        free_port(hub_port())
    };
    let hub_token = random_token();
    let hub_url = format!("http://127.0.0.1:{}", hub_port_value);
    let state = AppState {
        sidecar: Mutex::new(None),
        sidecar_info: Mutex::new(SidecarInfo {
            url,
            token,
            available: false,
            log_path: String::new(),
            error: String::new(),
        }),
        hub: Mutex::new(None),
        hub_info: Mutex::new(SidecarInfo {
            url: hub_url,
            token: hub_token,
            available: false,
            log_path: String::new(),
            error: String::new(),
        }),
    };

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_notification::init())
        .manage(state)
        .invoke_handler(tauri::generate_handler![get_sidecar_info, get_hub_info])
        .setup(move |app| {
            // Start the sidecar before the frontend loads, so
            // get_sidecar_info already knows whether it is up.
            //
            // Packaged build first: the `localbotz_sidecar` external
            // binary (tauri.conf.json `bundle.externalBin`) sits next
            // to the app exe. Dev fallback: the Python script.
            let token = app
                .state::<AppState>()
                .sidecar_info
                .lock()
                .unwrap()
                .token
                .clone();
            let resource_dir = effective_resource_dir(app);
            let log_path = app
                .path()
                .app_data_dir()
                .map(|d| d.join("logs").join("sidecar.log"))
                .unwrap_or_else(|_| PathBuf::from("sidecar.log"));
            if let Some(parent) = log_path.parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            shell_log(
                app,
                &format!("LocalBotz shell starting sidecar on port {port}; log: {}", log_path.display()),
            );

            let mut child: Option<SidecarChild> = None;
            let mut spawn_error = String::new();
            // Packaged binary next to the exe first, spawned directly
            // so stderr lands in the log file. (The shell-plugin
            // sidecar path swallowed stderr, so crashes were silent.)
            if let Some((path, launcher)) = find_sidecar() {
                let mut cmd = if launcher.is_empty() {
                    let mut c = Command::new(&path);
                    c.arg("--port").arg(port.to_string());
                    c
                } else {
                    let mut c = Command::new(&launcher[0]);
                    c.arg(&path).arg("--port").arg(port.to_string());
                    c
                };
                no_console_window(&mut cmd);
                cmd.env("LOCALBOTZ_SIDECAR_TOKEN", &token);
                cmd.env("LOCALBOTZ_LOG_FILE", &log_path);
                let hub = app.state::<AppState>().hub_info.lock().unwrap().clone();
                cmd.env("LOCALBOTZ_HUB_URL", &hub.url);
                cmd.env("LOCALBOTZ_HUB_TOKEN", &hub.token);
                if let Some(dir) = &resource_dir {
                    cmd.env("LOCALBOTZ_RESOURCE_DIR", dir);
                }
                if let Ok(log_file) = std::fs::OpenOptions::new()
                    .create(true)
                    .append(true)
                    .open(&log_path)
                {
                    if let Ok(err_file) = log_file.try_clone() {
                        cmd.stdout(log_file).stderr(err_file);
                    }
                }
                match cmd.spawn() {
                    Ok(c) => child = Some(SidecarChild::Std(c)),
                    Err(e) => {
                        spawn_error = format!("could not start {}: {e}", path.display());
                        shell_log(app, &format!("LocalBotz: {spawn_error}"));
                    }
                }
            }
            if child.is_none() {
                if let Ok(cmd) = app.shell().sidecar("localbotz_sidecar") {
                    let hub = app.state::<AppState>().hub_info.lock().unwrap().clone();
                    let mut cmd = cmd
                        .args(["--port", &port.to_string()])
                        .env("LOCALBOTZ_SIDECAR_TOKEN", &token)
                        .env("LOCALBOTZ_LOG_FILE", &log_path)
                        .env("LOCALBOTZ_HUB_URL", &hub.url)
                        .env("LOCALBOTZ_HUB_TOKEN", &hub.token);
                    if let Some(dir) = &resource_dir {
                        cmd = cmd.env("LOCALBOTZ_RESOURCE_DIR", dir);
                    }
                    match cmd.spawn() {
                        Ok((_rx, c)) => child = Some(SidecarChild::Shell(c)),
                        Err(e) => {
                            spawn_error = format!("packaged sidecar failed: {e}");
                            shell_log(app, &format!("LocalBotz: {spawn_error}"));
                        }
                    }
                } else if spawn_error.is_empty() {
                    spawn_error = "sidecar binary not found next to the app".to_string();
                    shell_log(app, "LocalBotz: sidecar not found; running without local services.");
                }
            }

            // PyInstaller one-file unpack + first-run antivirus scan
            // can take well over the old 15s on Windows. The frontend
            // also retries, so this wait mainly sets `available`.
            let available = match &child {
                Some(_) => wait_for_health(port, Duration::from_secs(25)),
                None => false,
            };
            if !available && spawn_error.is_empty() {
                spawn_error =
                    "sidecar did not answer its health check (see log)".to_string();
            }
            shell_log(
                app,
                &format!("LocalBotz sidecar available={available} error={spawn_error:?}"),
            );
            let state = app.state::<AppState>();
            *state.sidecar.lock().unwrap() = child;
            {
                let mut info = state.sidecar_info.lock().unwrap();
                info.available = available;
                info.log_path = log_path.display().to_string();
                info.error = spawn_error;
            }

            // Creator Hub sidecar (merged provider engine). Data
            // lives under the app data dir; merged mode means the
            // LocalBotz plan gates the hub (no second hub license).
            let hub_info = state.hub_info.lock().unwrap().clone();
            let mut hub_child: Option<Child> = None;
            if let Some(server_js) = find_hub_server(app) {
                let node = find_node(app);
                let data_dir = app
                    .path()
                    .app_data_dir()
                    .map(|d| d.join("hub"))
                    .unwrap_or_else(|_| PathBuf::from("hub-data"));
                let mut cmd = Command::new(&node);
                no_console_window(&mut cmd);
                cmd.arg(&server_js)
                    .env("PORT", hub_port_value.to_string())
                    // No HOST env: hub binds per Settings > Network
                    // (loopback unless network access is enabled).
                    .env("CREATOR_HUB_MERGED", "1")
                    .env("CREATOR_HUB_LOCAL_TOKEN", &hub_info.token)
                    .env("CREATOR_HUB_DATA_DIR", &data_dir);
                match cmd.spawn() {
                    Ok(c) => hub_child = Some(c),
                    Err(e) => eprintln!(
                        "LocalBotz: could not start Creator Hub with '{}' ({}): {}. Reinstall LocalBotz (bundled Node runtime missing) or set LOCALBOTZ_NODE.",
                        node.display(),
                        server_js.display(),
                        e
                    ),
                }
            } else {
                eprintln!("LocalBotz: hub/server.js not found; Hub page will show it as unreachable.");
            }
            let hub_available = match &hub_child {
                Some(_) => wait_for_health(hub_port_value, Duration::from_secs(10)),
                None => false,
            };
            *state.hub.lock().unwrap() = hub_child;
            state.hub_info.lock().unwrap().available = hub_available;

            // Deep links: localbotz://activate?code=... -> frontend event.
            let handle = app.handle().clone();
            app.deep_link().on_open_url(move |event| {
                for url in event.urls() {
                    if url.scheme() != "localbotz" {
                        continue;
                    }
                    let code = url
                        .query_pairs()
                        .find(|(k, _)| k == "code")
                        .map(|(_, v)| v.to_string());
                    if let Some(code) = code {
                        let _ = handle.emit("localbotz-activate", code);
                    }
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(child) = app_handle
                .state::<AppState>()
                .sidecar
                .lock()
                .unwrap()
                .take()
            {
                child.kill();
            }
            if let Some(mut hub) = app_handle.state::<AppState>().hub.lock().unwrap().take() {
                let _ = hub.kill();
                let _ = hub.wait();
            }
        }
    });
}
