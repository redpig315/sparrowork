//! SparrowWork —— Tauri 2 桌面壳主程序。
//!
//! 职责：
//! 1. 启动随包分发的 Python 引擎，找不到时回退到开发模式的 `python -m uvicorn`；
//! 2. 轮询 127.0.0.1:8765 直到引擎就绪（最多 30 秒）；
//! 3. 系统托盘：打开主窗口 / 重启引擎 / 退出，左键点击显示并聚焦窗口；
//! 4. 应用退出时（RunEvent::Exit）杀掉引擎子进程，避免后台残留；
//! 5. 暴露 `engine_status` 命令供前端调用。
//!
//! 说明：已在 Windows 上用 GNU host 工具链编译通过
//!       （tauri build --target x86_64-pc-windows-gnu --bundles nsis）。

// Release 构建声明为 GUI 子系统：启动不再弹出 CMD 控制台窗口。
// 所有 [引擎] 诊断均已写入 data/logs/shell.log，控制台输出仅供开发调试。
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::net::{SocketAddr, TcpStream};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::image::Image;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, State};

/// 引擎固定监听地址与端口。
const HOST: &str = "127.0.0.1";
const PORT: u16 = 8765;
/// 引擎就绪等待上限。
const ENGINE_TIMEOUT: Duration = Duration::from_secs(30);
/// Windows 下隐藏子进程控制台窗口（CREATE_NO_WINDOW）。
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// 全局保存引擎子进程句柄与启动诊断，供重启、退出与前端查询使用。
struct EngineState {
    child: Mutex<Option<Child>>,
    last_error: Mutex<String>,
    engine_path: Mutex<String>,
}

impl Default for EngineState {
    fn default() -> Self {
        Self {
            child: Mutex::new(None),
            last_error: Mutex::new(String::new()),
            engine_path: Mutex::new(String::new()),
        }
    }
}

/// `engine_status` 命令的返回值。
#[derive(serde::Serialize)]
struct EngineStatus {
    running: bool,
    host: String,
    port: u16,
    endpoint: String,
    engine_path: String,
    last_error: String,
}

/// 结束引擎子进程：Windows 用 taskkill /T 连带整棵进程树，再兜底 kill + wait。
fn kill_child(child: &mut Child) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let pid = child.id().to_string();
        // taskkill 是控制台程序，不隐藏窗口时会在退出/重启时闪一个黑色 CMD
        let _ = Command::new("taskkill")
            .args(["/PID", pid.as_str(), "/T", "/F"])
            .creation_flags(CREATE_NO_WINDOW)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    let _ = child.kill();
    let _ = child.wait();
}

/// 只做 TCP 连接探测，不引入额外 HTTP 客户端 crate。
/// 端口可连通即认为引擎已就绪；完整的 /api/health 检查由脚本与前端负责。
fn wait_for_engine(timeout: Duration) -> bool {
    let addr: SocketAddr = format!("{HOST}:{PORT}").parse().expect("地址格式固定");
    let start = Instant::now();
    while start.elapsed() < timeout {
        if TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok() {
            return true;
        }
        std::thread::sleep(Duration::from_millis(300));
    }
    false
}

/// 引擎壳日志：随包引擎目录下 data/logs/shell.log（找不到引擎时退回 exe 旁）。
/// GUI 模式下子进程 stdout/stderr 用 inherit 会丢到 nowhere，必须落文件才有诊断依据。
fn shell_log_path(engine_exe: Option<&std::path::Path>) -> Option<std::path::PathBuf> {
    let base = engine_exe
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .or_else(|| std::env::current_exe().ok()?.parent().map(|d| d.to_path_buf()))?;
    Some(base.join("data").join("logs"))
}

/// 简单秒级时间戳（不引第三方 crate）。
fn now_secs() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

/// 构造引擎启动命令：优先随包分发的 engine.exe，回退开发模式 python。
/// 返回 (命令, 随包引擎 exe 路径)。
fn build_engine_command(app: &AppHandle) -> (Command, Option<std::path::PathBuf>) {
    let port = PORT.to_string();
    // Tauri 2 对 bundle.resources 的相对路径映射随版本略有差异，逐个探测候选路径。
    let resource_dir = app
        .path()
        .resource_dir()
        .unwrap_or_else(|_| std::env::current_dir().unwrap_or_default());
    let candidates = [
        resource_dir.join("engine/engine.exe"),
        resource_dir.join("resources/engine/engine.exe"),
        resource_dir.join("engine.exe"),
    ];
    let packaged = candidates.iter().find(|p| p.exists()).cloned();

    let mut cmd = if let Some(exe) = packaged.clone() {
        println!("[引擎] 使用随包引擎：{}", exe.display());
        let mut c = Command::new(&exe);
        // 在引擎自身目录启动，便于读取随包的 skills/ 等资源
        if let Some(parent) = exe.parent() {
            c.current_dir(parent);
        }
        c.args(["--host", HOST, "--port", port.as_str()]);
        c
    } else {
        println!("[引擎] 未找到随包引擎，回退开发模式：python -m uvicorn");
        let mut c = Command::new("python");
        c.args([
            "-m",
            "uvicorn",
            "engine.main:app",
            "--host",
            HOST,
            "--port",
            port.as_str(),
        ]);
        // 开发模式下把工作目录指向项目根（src-tauri 的上一级），保证能 import engine
        if let Ok(cwd) = std::env::current_dir() {
            if let Some(root) = cwd.parent() {
                c.current_dir(root);
            }
        }
        c
    };

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    (cmd, packaged)
}

/// 把一行诊断写入壳日志（尽力而为，失败不阻断主流程）。
fn log_line(path: Option<&std::path::PathBuf>, text: &str) {
    if let Some(p) = path {
        use std::io::Write;
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(p) {
            let _ = writeln!(f, "[{:.3}] {}", now_secs(), text);
        }
    }
}

/// 端口被非本壳子进程的 engine.exe 占用时（典型：上一版本残留 / 升级后未退出），
/// wait_for_engine 会误判「引擎就绪」，UI 一直连着旧版引擎——新功能看似全部失效。
/// 本产品独占 engine.exe 这个映像名，直接按名清掉即可。
fn kill_stale_engines(log: Option<&std::path::PathBuf>) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        log_line(log, "stale engine on port: killing engine.exe by image name");
        let _ = Command::new("taskkill")
            .args(["/F", "/T", "/IM", "engine.exe"])
            .creation_flags(CREATE_NO_WINDOW)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    std::thread::sleep(Duration::from_millis(800));
}

/// 启动（或重启）引擎，并等待就绪。全程诊断写入 data/logs/shell.log。
fn launch_engine(app: &AppHandle) -> Result<(), String> {
    let state = app.state::<EngineState>();
    let mut guard = state
        .child
        .lock()
        .map_err(|e| format!("引擎状态锁失败：{e}"))?;

    if let Some(mut old) = guard.take() {
        println!("[引擎] 正在停止旧进程…");
        kill_child(&mut old);
    }

    let (mut cmd, engine_exe) = build_engine_command(app);

    // 记录引擎路径，并把 stdout/stderr 落日志（GUI 下 inherit 无处输出）
    let log_dir = shell_log_path(engine_exe.as_deref());
    let log_file = log_dir.as_ref().map(|d| {
        let _ = std::fs::create_dir_all(d);
        d.join("shell.log")
    });
    if let Some(exe) = &engine_exe {
        *state.engine_path.lock().unwrap_or_else(|e| e.into_inner()) =
            exe.display().to_string();
    }
    log_line(
        log_file.as_ref(),
        &format!("launch: exe={:?} port={PORT}", engine_exe),
    );

    // 端口先被占=有残留引擎在应答（不是本壳子进程），必须先清掉，
    // 否则 wait_for_engine 直接成功，壳以为启动了自己的新版引擎。
    if wait_for_engine(Duration::from_millis(700)) {
        println!("[引擎] 端口 {PORT} 已被占用，清理残留 engine.exe…");
        kill_stale_engines(log_file.as_ref());
    }

    // 原写法 `open(log_file.as_ref().unwrap())` 在 match 求值时无条件执行，
    // log_dir 为 None 时会 panic；改为 and_then 链，任一步失败都回退 inherit。
    let log_redirect = log_file.as_ref().and_then(|lf| {
        std::fs::OpenOptions::new().create(true).append(true)
            .open(lf).ok()
            .and_then(|f| f.try_clone().ok().map(|f2| (f2, f)))
    });
    match (&log_file, log_redirect) {
        (Some(_), Some((f2, f))) => {
            cmd.stdout(Stdio::from(f2));
            cmd.stderr(Stdio::from(f));
        }
        _ => {
            cmd.stdout(Stdio::inherit()).stderr(Stdio::inherit());
        }
    }

    let child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            let msg = format!("启动引擎失败：{e}");
            log_line(log_file.as_ref(), &msg);
            *state.last_error.lock().unwrap_or_else(|e| e.into_inner()) = msg.clone();
            return Err(msg);
        }
    };
    println!("[引擎] 已启动，PID={}", child.id());
    log_line(log_file.as_ref(), &format!("spawned pid={}", child.id()));
    *guard = Some(child);
    drop(guard); // 等待期间不持有锁，engine_status 仍可被前端查询

    if wait_for_engine(ENGINE_TIMEOUT) {
        println!("[引擎] 就绪：http://{HOST}:{PORT}/api/health");
        log_line(log_file.as_ref(), "ready");
        *state.last_error.lock().unwrap_or_else(|e| e.into_inner()) = String::new();
        Ok(())
    } else {
        let msg = format!("引擎启动超时（30 秒），请查看日志 {}", log_file.as_ref().map(|p| p.display().to_string()).unwrap_or_default());
        log_line(log_file.as_ref(), &msg);
        *state.last_error.lock().unwrap_or_else(|e| e.into_inner()) = msg.clone();
        Err(msg)
    }
}

/// 显示并聚焦主窗口（托盘左键 / 「打开主窗口」菜单共用）。
fn show_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// 构建系统托盘与菜单。
fn setup_tray(app: &AppHandle) -> Result<(), Box<dyn std::error::Error>> {
    let open = MenuItem::with_id(app, "open", "打开主窗口", true, None::<&str>)?;
    let restart = MenuItem::with_id(app, "restart", "重启引擎", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open, &restart, &quit])?;

    // 托盘图标直接打包进二进制，不依赖平台默认窗口图标
    let icon = Image::from_bytes(include_bytes!("../icons/32x32.png"))?;

    // 保持句柄绑定，避免托盘图标被立即释放
    let _tray = TrayIconBuilder::new()
        .icon(icon)
        .menu(&menu)
        .tooltip("SparrowWork")
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "open" => show_main_window(app),
            "restart" => {
                let handle = app.clone();
                std::thread::spawn(move || {
                    if let Err(e) = launch_engine(&handle) {
                        eprintln!("[引擎] 重启失败：{e}");
                    }
                });
            }
            "quit" => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_main_window(tray.app_handle());
            }
        })
        .build(app)?;
    Ok(())
}

/// 前端可调用：返回引擎是否在运行、监听地址、路径与最近一次启动错误。
#[tauri::command]
fn engine_status(state: State<'_, EngineState>) -> EngineStatus {
    let running = state
        .child
        .lock()
        .map(|mut guard| {
            guard
                .as_mut()
                .map(|child| matches!(child.try_wait(), Ok(None)))
                .unwrap_or(false)
        })
        .unwrap_or(false);
    EngineStatus {
        running,
        host: HOST.into(),
        port: PORT,
        endpoint: format!("http://{HOST}:{PORT}"),
        engine_path: state
            .engine_path
            .lock()
            .map(|g| g.clone())
            .unwrap_or_default(),
        last_error: state
            .last_error
            .lock()
            .map(|g| g.clone())
            .unwrap_or_default(),
    }
}

/// 前端可调用：读取与本机引擎配套的随机访问令牌。
#[tauri::command]
fn engine_token(state: State<'_, EngineState>) -> Result<String, String> {
    let engine = state.engine_path.lock().ok().and_then(|g| {
        std::path::PathBuf::from(&*g).parent().map(|p| p.join("data/engine_token"))
    });
    let mut candidates: Vec<std::path::PathBuf> = engine.into_iter().collect();
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd.join("data/engine_token"));
        candidates.push(cwd.parent().unwrap_or(&cwd).join("data/engine_token"));
    }
    for path in candidates {
        if let Ok(token) = std::fs::read_to_string(path) {
            let token = token.trim().to_string();
            if !token.is_empty() {
                return Ok(token);
            }
        }
    }
    Err("引擎访问令牌尚未生成，请稍后重试".into())
}

/// 前端可调用：重启引擎（UI「重启引擎」按钮走这里）。
#[tauri::command]
fn restart_engine(app: AppHandle) -> Result<(), String> {
    std::thread::spawn(move || {
        if let Err(e) = launch_engine(&app) {
            eprintln!("[引擎] 重启失败：{e}");
        }
    });
    Ok(())
}

/// 前端可调用：返回桌面壳版本号（与 tauri.conf.json / Cargo.toml 同源）。
#[tauri::command]
fn app_version() -> String {
    env!("CARGO_PKG_VERSION").to_string()
}

/// 前端可调用：在资源管理器中打开文件 / 目录。
/// - reveal=false 且是目录：直接打开目录；
/// - 其他（文件）：用系统默认程序打开该文件；
/// - reveal=true：在资源管理器中定位（选中）该文件/目录。
#[tauri::command]
fn open_path(path: String, reveal: Option<bool>) -> Result<(), String> {
    let p = std::path::PathBuf::from(&path);
    if !p.exists() {
        return Err(format!("路径不存在：{path}"));
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let mut cmd = Command::new("explorer.exe");
        cmd.creation_flags(CREATE_NO_WINDOW);
        if reveal.unwrap_or(false) {
            // explorer /select, 后必须紧跟路径（逗号是参数的一部分）
            cmd.arg(format!("/select,{}", p.display()));
        } else {
            cmd.arg(&p);
        }
        cmd.spawn().map_err(|e| format!("打开失败：{e}"))?;
        Ok(())
    }
    #[cfg(not(windows))]
    {
        let mut cmd = Command::new("xdg-open");
        cmd.arg(&p);
        cmd.spawn().map_err(|e| format!("打开失败：{e}"))?;
        Ok(())
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .manage(EngineState::default())
        .setup(|app| {
            let handle = app.handle().clone();
            setup_tray(&handle)?;
            // 主窗口标题带上版本号，用户一眼可核对升级是否生效
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.set_title(&format!("SparrowWork v{}", env!("CARGO_PKG_VERSION")));
            }
            // 后台线程启动引擎，避免 30 秒探测阻塞窗口显示
            std::thread::spawn(move || {
                if let Err(e) = launch_engine(&handle) {
                    eprintln!("[引擎] {e}");
                }
            });
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                // 关闭主窗口时隐藏到托盘，托盘「退出」才真正结束应用
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .invoke_handler(tauri::generate_handler![engine_status, engine_token, restart_engine, open_path, app_version])
        .build(tauri::generate_context!())
        .expect("启动 Tauri 应用失败")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                let state = app.state::<EngineState>();
                // 先把 guard 绑定为局部变量，确保其析构早于 state，
                // 避免 if-let 临时值延长对 state 的借用（E0597）。
                let mut guard = state.child.lock().unwrap_or_else(|e| e.into_inner());
                if let Some(mut child) = guard.take() {
                    kill_child(&mut child);
                    println!("[引擎] 已停止，无残留进程");
                }
            }
        });
}
