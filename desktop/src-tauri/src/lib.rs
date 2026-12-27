//! Tauri shell for the companion panel (T29).
//!
//! - Starts the Python core as a child process, reads its one-line JSON handshake
//!   `{"event":"ready","port":…,"token":…}` from the pipe and hands port + token to the web view. The token never
//!   touches a file or a URL. The core is stopped when the window app exits.
//! - If the core stops by itself it is started again, after a pause that grows while it keeps failing.
//! - Window behaviours: dock to the left/right edge of the monitor the panel is on (remembered per monitor layout),
//!   float, mini bar (380 × 56), always-on-top, and a global Ctrl+Alt+J hotkey to show/hide.
//! - Nothing here calls `set_focus` on updates, so the panel never takes keyboard focus away from MT5.
//! - T22: `open_dashboard` opens the full dashboard as a second, normal window (title bar, resizable, not on top).
//!   It talks to the same core; the web view tells the two apart by the window label.

use std::collections::HashMap;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, RunEvent, WebviewWindow};
use tauri_plugin_global_shortcut::{Shortcut, ShortcutState};

const PANEL_WIDTH: f64 = 380.0;
const MINI_HEIGHT: f64 = 56.0;
const FLOAT_HEIGHT: f64 = 860.0; // logical px; capped to the screen's usable height

#[derive(Clone, Serialize, Deserialize)]
struct CoreInfo {
    port: u16,
    token: String,
}

#[derive(Default)]
struct Shell {
    core: Mutex<Option<CoreInfo>>,
    child: Mutex<Option<Child>>,
    side: Mutex<String>, // "left" | "right" | "float"
    mini: Mutex<bool>,
    error: Mutex<Option<String>>,
    run: AtomicU32,   // goes up whenever the core is started or stopped on purpose
    fails: AtomicU32, // stops in a row, each soon after a start
}

// ------------------------------------------------------------------ core process

/// The packed core that the installer puts next to the window (T25). None in a development build.
fn packed_core(app: &AppHandle) -> Option<PathBuf> {
    if cfg!(debug_assertions) || std::env::var_os("TC_PYTHON").is_some() {
        return None;
    }
    // without the "\\\\?\\" prefix Tauri adds: Windows refuses such a path as a working directory
    let dir = app.path().resource_dir().ok()?;
    let dir = PathBuf::from(dir.to_string_lossy().trim_start_matches(r"\\?\").to_string());
    Some(dir.join("core").join("app-core.exe")).filter(|p| p.exists())
}

fn core_command(app: &AppHandle, log: Option<std::fs::File>) -> Command {
    if let Some(exe) = packed_core(app) {
        let mut cmd = Command::new(&exe);
        cmd.args(["--port", "0"]).current_dir(exe.parent().unwrap_or(&exe));
        return piped(cmd, log);
    }
    let python = std::env::var("TC_PYTHON").map(PathBuf::from).unwrap_or_else(|_| {
        // not %LOCALAPPDATA%: packaged apps see a private copy of it (see scripts/setup.ps1)
        PathBuf::from(std::env::var("USERPROFILE").unwrap_or_default())
            .join(".trading-companion")
            .join("venv")
            .join("Scripts")
            .join("python.exe")
    });
    let core_dir = std::env::var("TC_CORE_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|_| {
            // <repo>/desktop/src-tauri -> <repo>/core, without ".." (Windows refuses it as a working directory)
            let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
            manifest.ancestors().nth(2).unwrap_or(&manifest).join("core")
        });
    // The real launcher (T23): MT5 if onboarding chose it, otherwise practice prices.
    let module = std::env::var("TC_CORE_MODULE").unwrap_or_else(|_| "app".into());
    let mut cmd = Command::new(python);
    cmd.args(["-m", &module, "--port", "0"]);
    if cfg!(debug_assertions) {
        cmd.args(["--ui-origin", "http://localhost:5173"]); // `tauri dev` serves the panel from Vite
    }
    cmd.current_dir(core_dir);
    piped(cmd, log)
}

const GIVE_UP: u32 = 10;
const SETTLED: Duration = Duration::from_secs(300); // a core that ran this long was healthy

/// How many stops in a row this is, and how long to wait before starting again (None: give up).
fn next_try(fails: u32, ran: Duration) -> (u32, Option<Duration>) {
    let fails = if ran >= SETTLED { 1 } else { fails + 1 };
    let wait = (fails < GIVE_UP).then(|| Duration::from_secs((1u64 << fails).min(60)));
    (fails, wait)
}

/// The core stopped without being asked to: say so, wait, start it again. Runs on the thread that read its output.
fn core_stopped(app: &AppHandle, run: u32, ran: Duration, failure: Option<String>) {
    let shell = app.state::<Shell>();
    if shell.run.load(Ordering::SeqCst) != run {
        return; // stopped or replaced on purpose
    }
    let (fails, wait) = next_try(shell.fails.load(Ordering::SeqCst), ran);
    shell.fails.store(fails, Ordering::SeqCst);
    *shell.core.lock().unwrap() = None;
    let why = failure.unwrap_or_else(|| "The trading core stopped".into());
    let msg = match wait {
        Some(_) => format!("{why}. Starting it again…"),
        None => format!("{why}. It keeps stopping, so the app no longer restarts it. Close the app and open it again."),
    };
    eprintln!("[shell] {msg}");
    *shell.error.lock().unwrap() = Some(msg.clone());
    let _ = app.emit("core-error", msg);
    let Some(wait) = wait else { return };
    std::thread::sleep(wait);
    if shell.run.load(Ordering::SeqCst) == run {
        start_core(app);
    }
}

/// stdout carries only the handshake; the core's own messages go to the log file; no console window.
fn piped(mut cmd: Command, log: Option<std::fs::File>) -> Command {
    cmd.env("TC_SHELL", "1"); // someone starts the core again when it ends itself
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(log.map(Stdio::from).unwrap_or_else(Stdio::null));
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW: no console window pops up
    }
    cmd
}

fn start_core(app: &AppHandle) {
    let shell = app.state::<Shell>();
    let run = shell.run.fetch_add(1, Ordering::SeqCst) + 1;
    let began = Instant::now();
    // The core's own messages (stderr) go to core.log in the app's log folder; stdout carries only the handshake.
    let log = app.path().app_log_dir().ok().and_then(|d| {
        std::fs::create_dir_all(&d).ok()?;
        let _ = std::fs::rename(d.join("core.log"), d.join("core.previous.log")); // why the last one stopped
        std::fs::File::create(d.join("core.log")).ok()
    });
    let cmd = core_command(app, log);
    eprintln!("[shell] starting core: {:?} in {:?}", cmd.get_program(), cmd.get_current_dir());
    let mut cmd = cmd;
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            let msg = format!("Could not start the trading core: {e}");
            eprintln!("[shell] {msg}");
            *shell.error.lock().unwrap() = Some(msg.clone());
            let _ = app.emit("core-error", msg);
            return;
        }
    };
    let stdout = child.stdout.take().expect("piped stdout");
    *shell.child.lock().unwrap() = Some(child);
    let app = app.clone();
    std::thread::spawn(move || {
        let mut ready = false;
        let mut failure: Option<String> = None;
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            if ready {
                continue; // keep draining so the core never blocks on a full pipe
            }
            if let Ok(v) = serde_json::from_str::<serde_json::Value>(&line) {
                if v["event"] == "error" {
                    // e.g. another core is already running on the same data
                    failure = v["message"].as_str().map(str::to_string);
                }
                if v["event"] == "ready" {
                    if let (Some(port), Some(token)) = (v["port"].as_u64(), v["token"].as_str()) {
                        let info = CoreInfo { port: port as u16, token: token.to_string() };
                        *app.state::<Shell>().core.lock().unwrap() = Some(info.clone());
                        *app.state::<Shell>().error.lock().unwrap() = None;
                        eprintln!("[shell] core ready on port {}", info.port);
                        let _ = app.emit("core-ready", info);
                        ready = true;
                    }
                }
            }
        }
        core_stopped(&app, run, began.elapsed(), failure);
    });
}

fn stop_core(app: &AppHandle) {
    app.state::<Shell>().run.fetch_add(1, Ordering::SeqCst);
    if let Some(mut child) = app.state::<Shell>().child.lock().unwrap().take() {
        let _ = child.kill();
        let _ = child.wait();
    }
}

// ------------------------------------------------------------------ docking

fn layout_key(win: &WebviewWindow) -> String {
    let mut parts: Vec<String> = win
        .available_monitors()
        .unwrap_or_default()
        .iter()
        .map(|m| format!("{}x{}@{},{}", m.size().width, m.size().height, m.position().x, m.position().y))
        .collect();
    parts.sort();
    parts.join("|")
}

fn prefs_path(app: &AppHandle) -> Option<PathBuf> {
    app.path().app_config_dir().ok().map(|d| d.join("dock.json"))
}

fn load_prefs(app: &AppHandle) -> HashMap<String, String> {
    prefs_path(app)
        .and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn save_side(app: &AppHandle, key: String, side: &str) {
    let mut prefs = load_prefs(app);
    prefs.insert(key, side.to_string());
    if let Some(p) = prefs_path(app) {
        let _ = std::fs::create_dir_all(p.parent().unwrap());
        let _ = std::fs::write(p, serde_json::to_string_pretty(&prefs).unwrap_or_default());
    }
}

fn place(win: &WebviewWindow, side: &str, mini: bool) -> tauri::Result<()> {
    let Some(monitor) = win.current_monitor()?.or(win.primary_monitor()?) else {
        return Ok(());
    };
    let scale = monitor.scale_factor();
    let area = monitor.work_area(); // screen minus the taskbar
    let w = (PANEL_WIDTH * scale).round() as u32;
    let h = if mini { (MINI_HEIGHT * scale).round() as u32 } else { area.size.height };
    win.set_size(PhysicalSize::new(w, h))?;
    let x = match side {
        "left" => area.position.x,
        "right" => area.position.x + area.size.width as i32 - w as i32,
        _ => {
            // float: keep wherever the user dragged it, but never taller than the screen or hanging off its edges
            let full = ((FLOAT_HEIGHT * scale).round() as u32).min(area.size.height);
            let fh = if mini { h } else { full };
            win.set_size(PhysicalSize::new(w, fh))?;
            let pos = win.outer_position()?;
            let max_x = area.position.x + area.size.width as i32 - w as i32;
            let max_y = area.position.y + area.size.height as i32 - fh as i32;
            let fx = pos.x.clamp(area.position.x, max_x.max(area.position.x));
            let fy = pos.y.clamp(area.position.y, max_y.max(area.position.y));
            win.set_position(PhysicalPosition::new(fx, fy))?;
            return Ok(());
        }
    };
    win.set_position(PhysicalPosition::new(x, area.position.y))?;
    Ok(())
}

// ------------------------------------------------------------------ commands

#[tauri::command]
fn core_info(shell: tauri::State<Shell>) -> Result<Option<CoreInfo>, String> {
    if let Some(e) = shell.error.lock().unwrap().clone() {
        return Err(e);
    }
    Ok(shell.core.lock().unwrap().clone())
}

#[tauri::command]
fn dock(app: AppHandle, win: WebviewWindow, side: String) -> Result<(), String> {
    if !matches!(side.as_str(), "left" | "right" | "float") {
        return Err("side must be left, right or float".into());
    }
    let shell = app.state::<Shell>();
    *shell.side.lock().unwrap() = side.clone();
    let mini = *shell.mini.lock().unwrap();
    place(&win, &side, mini).map_err(|e| e.to_string())?;
    save_side(&app, layout_key(&win), &side);
    Ok(())
}

#[tauri::command]
fn set_mini(app: AppHandle, win: WebviewWindow, on: bool) -> Result<(), String> {
    let shell = app.state::<Shell>();
    *shell.mini.lock().unwrap() = on;
    let side = shell.side.lock().unwrap().clone();
    place(&win, &side, on).map_err(|e| e.to_string())
}

#[tauri::command]
fn set_on_top(win: WebviewWindow, on: bool) -> Result<(), String> {
    win.set_always_on_top(on).map_err(|e| e.to_string())
}

/// Stop the core and start it again (the price source changed in setup). The page reloads and reconnects.
#[tauri::command]
fn restart_core(app: AppHandle) {
    stop_core(&app);
    app.state::<Shell>().fails.store(0, Ordering::SeqCst);
    {
        let shell = app.state::<Shell>();
        *shell.core.lock().unwrap() = None;
        *shell.error.lock().unwrap() = None;
    }
    start_core(&app);
}

/// T22: open the full dashboard window, or bring it forward if it is already open. Only ever called when the user
/// presses "Open full app", so taking focus here is what they asked for.
/// Must stay ``async``: creating a window in a synchronous command freezes the whole app on Windows.
#[tauri::command]
async fn open_dashboard(app: AppHandle) -> Result<(), String> {
    if let Some(win) = app.get_webview_window("dashboard") {
        let _ = win.unminimize();
        win.show().map_err(|e| e.to_string())?;
        return win.set_focus().map_err(|e| e.to_string());
    }
    tauri::WebviewWindowBuilder::new(&app, "dashboard", tauri::WebviewUrl::App("index.html".into()))
        .title("Trading Companion")
        .inner_size(1280.0, 800.0)
        .min_inner_size(1024.0, 640.0)
        .resizable(true)
        .decorations(true)
        .build()
        .map(|_| ())
        .map_err(|e| e.to_string())
}

#[tauri::command]
fn window_state(app: AppHandle) -> serde_json::Value {
    let shell = app.state::<Shell>();
    let side = shell.side.lock().unwrap().clone();
    let mini = *shell.mini.lock().unwrap();
    serde_json::json!({ "side": side, "mini": mini })
}

// ------------------------------------------------------------------ app

#[cfg_attr(mobile, tauri::mobile_entry_point)]
/// Put the panel in a Windows job object that kills everything in it when its last handle closes. The handle is
/// never closed by us, so Windows closes it when the panel process ends for any reason (normal exit, Ctrl+C, Task
/// Manager, crash). Child processes started afterwards (the Python core and the interpreter it launches) join the
/// job automatically, so they can never outlive the panel and keep an MT5 connection open.
#[cfg(windows)]
fn end_children_with_panel() {
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows_sys::Win32::System::Threading::GetCurrentProcess;
    // SAFETY: plain Win32 calls with a zeroed POD struct of the right size; the job handle is deliberately leaked.
    unsafe {
        let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if job.is_null() {
            eprintln!("[shell] could not create job object; the core may outlive a crashed panel");
            return;
        }
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let ok = SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const core::ffi::c_void,
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        ) != 0
            && AssignProcessToJobObject(job, GetCurrentProcess()) != 0;
        if !ok {
            eprintln!("[shell] could not join job object; the core may outlive a crashed panel");
        }
    }
}

#[cfg(not(windows))]
fn end_children_with_panel() {}

pub fn run() {
    end_children_with_panel();
    let toggle: Shortcut = "ctrl+alt+j".parse().expect("valid shortcut");
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_shortcuts([toggle])
                .expect("register Ctrl+Alt+J")
                .with_handler(|app, _shortcut, event| {
                    if event.state() != ShortcutState::Pressed {
                        return;
                    }
                    if let Some(win) = app.get_webview_window("main") {
                        if win.is_visible().unwrap_or(false) {
                            let _ = win.hide();
                        } else {
                            let _ = win.show(); // shown on request only: the user pressed the hotkey
                        }
                    }
                })
                .build(),
        )
        .manage(Shell::default())
        .invoke_handler(tauri::generate_handler![core_info, dock, set_mini, set_on_top, window_state, restart_core, open_dashboard])
        .setup(|app| {
            let handle = app.handle().clone();
            start_core(&handle);
            if let Some(win) = app.get_webview_window("main") {
                let side = load_prefs(&handle).get(&layout_key(&win)).cloned().unwrap_or_else(|| "right".into());
                *handle.state::<Shell>().side.lock().unwrap() = side.clone();
                let _ = place(&win, &side, false);
                let _ = win.show();
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the app");
    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            stop_core(handle);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restarts_wait_longer_each_time_then_give_up() {
        let (mut fails, mut waits) = (0, vec![]);
        loop {
            let (n, wait) = next_try(fails, Duration::from_secs(5));
            fails = n;
            match wait {
                Some(w) => waits.push(w.as_secs()),
                None => break,
            }
        }
        assert_eq!(waits, [2, 4, 8, 16, 32, 60, 60, 60, 60]);
        // a crash after a long healthy run starts the count again
        assert_eq!(next_try(9, SETTLED), (1, Some(Duration::from_secs(2))));
    }
}
