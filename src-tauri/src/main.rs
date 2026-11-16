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

#[derive(Serialize, Clone)]
struct SidecarInfo {
    url: String,
    token: String,
    available: bool,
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
}

#[tauri::command]
fn get_sidecar_info(state: tauri::State<'_, AppState>) -> SidecarInfo {
    state.sidecar_info.lock().unwrap().clone()
}

fn random_token() -> String {
    let mut buf = [0u8; 32];
    getrandom::fill(&mut buf).expect("random token");
    buf.iter().map(|b| format!("{:02x}", b)).collect()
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
    let port = sidecar_port();
    let token = random_token();
    let url = format!("http://127.0.0.1:{}", port);

    let state = AppState {
        sidecar: Mutex::new(None),
        sidecar_info: Mutex::new(SidecarInfo {
            url,
            token,
            available: false,
        }),
    };

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_notification::init())
        .manage(state)
        .invoke_handler(tauri::generate_handler![get_sidecar_info])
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

            let mut child: Option<SidecarChild> = None;
            if let Ok(cmd) = app.shell().sidecar("localbotz_sidecar") {
                let mut cmd = cmd
                    .args(["--port", &port.to_string()])
                    .env("LOCALBOTZ_SIDECAR_TOKEN", &token);
                if let Some(dir) = &resource_dir {
                    cmd = cmd.env("LOCALBOTZ_RESOURCE_DIR", dir);
                }
                match cmd.spawn() {
                    Ok((_rx, c)) => child = Some(SidecarChild::Shell(c)),
                    Err(e) => eprintln!("LocalBotz: packaged sidecar failed ({e}); trying dev script."),
                }
            }
            if child.is_none() {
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
                    cmd.env("LOCALBOTZ_SIDECAR_TOKEN", &token);
                    if let Some(dir) = &resource_dir {
                        cmd.env("LOCALBOTZ_RESOURCE_DIR", dir);
                    }
                    match cmd.spawn() {
                        Ok(c) => child = Some(SidecarChild::Std(c)),
                        Err(e) => eprintln!(
                            "LocalBotz: could not start sidecar ({}): {}",
                            path.display(),
                            e
                        ),
                    }
                } else {
                    eprintln!("LocalBotz: sidecar not found; running without local services.");
                }
            }

            let available = match &child {
                Some(_) => wait_for_health(port, Duration::from_secs(15)),
                None => false,
            };
            let state = app.state::<AppState>();
            *state.sidecar.lock().unwrap() = child;
            state.sidecar_info.lock().unwrap().available = available;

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
        }
    });
}
