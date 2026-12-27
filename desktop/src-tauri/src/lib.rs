use std::fs::File;
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Manager, RunEvent, Url, WebviewWindow};

struct BackendProcess(Mutex<Option<Child>>);

fn pick_port() -> u16 {
    TcpListener::bind("127.0.0.1:0")
        .and_then(|l| l.local_addr())
        .map(|addr| addr.port())
        .unwrap_or(8765)
}

fn default_workspace(app: &AppHandle) -> PathBuf {
    if let Ok(ws) = std::env::var("EMOTE_WORKSPACE") {
        if !ws.trim().is_empty() {
            return PathBuf::from(ws);
        }
    }
    if let Ok(base) = app.path().app_data_dir() {
        return base.join("workspace");
    }
    std::env::current_dir()
        .unwrap_or_else(|_| PathBuf::from("."))
        .join("emote-workspace")
}

fn project_root() -> PathBuf {
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    manifest
        .join("..")
        .join("..")
        .canonicalize()
        .unwrap_or(manifest)
}

fn find_sidecar(resource_dir: &Path) -> Option<PathBuf> {
    let candidates = [
        resource_dir.join("sidecar").join("emote-backend.exe"),
        resource_dir.join("sidecar").join("emote-backend"),
        resource_dir.join("emote-backend.exe"),
        resource_dir.join("emote-backend"),
        resource_dir
            .join("emote-backend-x86_64-pc-windows-msvc.exe"),
    ];
    for candidate in candidates {
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

fn wait_for_port(port: u16, timeout: Duration) -> bool {
    let addr = format!("127.0.0.1:{port}");
    let started = Instant::now();
    while started.elapsed() < timeout {
        if TcpStream::connect_timeout(
            &addr.parse().unwrap_or_else(|_| "127.0.0.1:8765".parse().unwrap()),
            Duration::from_millis(300),
        )
        .is_ok()
        {
            return true;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    false
}

fn spawn_backend(app: &AppHandle) -> Result<(Child, String), String> {
    let port = pick_port();
    let workspace = default_workspace(app);
    let log_dir = workspace.join(".emote-app").join("logs");
    let _ = std::fs::create_dir_all(&log_dir);
    let log_file = File::create(log_dir.join("desktop-backend.log")).ok();
    let stdout = log_file
        .as_ref()
        .and_then(|f| f.try_clone().ok())
        .map(Stdio::from)
        .unwrap_or_else(Stdio::null);
    let stderr = log_file.map(Stdio::from).unwrap_or_else(Stdio::null);

    let resource_dir = app
        .path()
        .resource_dir()
        .unwrap_or_else(|_| project_root());
    let args = vec![
        "--host".to_string(),
        "127.0.0.1".to_string(),
        "--port".to_string(),
        port.to_string(),
        "--workspace".to_string(),
        workspace.to_string_lossy().to_string(),
        "--mode".to_string(),
        "desktop".to_string(),
    ];

    let mut command = if let Some(sidecar) = find_sidecar(&resource_dir) {
        Command::new(sidecar)
    } else {
        // Fallback for development: run the Python backend from the repo.
        let python = std::env::var("EMOTE_PYTHON").unwrap_or_else(|_| "python".to_string());
        let mut cmd = Command::new(python);
        cmd.arg("-m").arg("backend");
        cmd.current_dir(project_root());
        cmd
    };
    command
        .args(&args)
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::null())
        .stdout(stdout)
        .stderr(stderr);

    let child = command
        .spawn()
        .map_err(|err| format!("启动 Python Sidecar 失败：{err}"))?;
    if !wait_for_port(port, Duration::from_secs(45)) {
        return Err(format!("后端启动超时（端口 {port}）"));
    }
    Ok((child, format!("http://127.0.0.1:{port}/")))
}

fn navigate_main(window: &WebviewWindow, url: &str) {
    if let Ok(parsed) = url.parse::<Url>() {
        let _ = window.navigate(parsed);
    }
}

fn stop_backend(app: &AppHandle) {
    if let Some(state) = app.try_state::<BackendProcess>() {
        if let Ok(mut guard) = state.0.lock() {
            if let Some(mut child) = guard.take() {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

pub fn run() {
    let app = tauri::Builder::default()
        .setup(|app| {
            let handle = app.handle().clone();
            let (child, url) = spawn_backend(&handle)
                .map_err(|err| -> Box<dyn std::error::Error> { err.into() })?;
            app.manage(BackendProcess(Mutex::new(Some(child))));

            if let Some(window) = app.get_webview_window("main") {
                navigate_main(&window, &url);
            }

            let show_item = MenuItem::with_id(&handle, "show", "显示窗口", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(&handle, "quit", "退出", true, None::<&str>)?;
            let menu = Menu::with_items(&handle, &[&show_item, &quit_item])?;
            let mut tray = TrayIconBuilder::new()
                .menu(&menu)
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => {
                        if let Some(window) = app.get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.set_focus();
                        }
                    }
                    "quit" => {
                        stop_backend(app);
                        app.exit(0);
                    }
                    _ => {}
                });
            if let Some(icon) = handle.default_window_icon() {
                tray = tray.icon(icon.clone());
            }
            tray.build(&handle)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building emote-danmaku desktop");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            stop_backend(app_handle);
        }
    });
}
