// Prevents additional console window on Windows in release
#![cfg_attr(
    all(not(debug_assertions), target_os = "windows"),
    windows_subsystem = "windows"
)]

use std::io::{BufRead, BufReader};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::{Emitter, Manager, State};

/// 后端监听地址与端口环境变量（与 backend/config.py 保持一致）
const BACKEND_HOST: &str = "127.0.0.1";
const BACKEND_PORT_ENV: &str = "BACKEND_PORT";
/// 开发模式固定端口：Vite 代理无法得知 Rust 随机选的端口，所以 debug 构建沿用该端口
const DEV_BACKEND_PORT: u16 = 5000;
/// 等待后端就绪的最长时间。onedir 不再需要每次解压，正常几秒内就绪
const READY_TIMEOUT: Duration = Duration::from_secs(60);
/// 前端据此事件得知后端状态
const EVENT_BACKEND_READY: &str = "backend-ready";

/// 后端子进程与端口状态
struct Backend {
    child: Mutex<Option<Child>>,
    port: u16,
    ready: Mutex<bool>,
}

/// Windows：把当前进程放入 Job Object（KILL_ON_JOB_CLOSE）。
/// 之后派生的 sidecar 会继承该 Job，应用无论是正常退出、被 `tauri dev` 重编译杀掉还是崩溃，
/// 系统都会一并终止它，避免残留的 python-backend.exe 占用端口或锁住 target/debug 下的文件。
#[cfg(windows)]
fn bind_children_to_app_lifetime() {
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows_sys::Win32::System::Threading::GetCurrentProcess;

    unsafe {
        let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if job.is_null() {
            eprintln!("[Backend] 创建 Job Object 失败");
            return;
        }
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let ok = SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const _,
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        );
        if ok == 0 || AssignProcessToJobObject(job, GetCurrentProcess()) == 0 {
            eprintln!("[Backend] 设置 Job Object 失败（可能已处于其它 Job 中）");
        }
        // 故意不关闭 job 句柄：进程退出时句柄由系统关闭，从而触发 KILL_ON_JOB_CLOSE
    }
}

#[cfg(not(windows))]
fn bind_children_to_app_lifetime() {}

/// 选择后端端口：debug 用固定端口（供 Vite 代理），release 向系统申请空闲端口。
fn pick_port() -> u16 {
    if cfg!(debug_assertions) {
        std::env::var(BACKEND_PORT_ENV)
            .ok()
            .and_then(|v| v.trim().parse().ok())
            .unwrap_or(DEV_BACKEND_PORT)
    } else {
        TcpListener::bind((BACKEND_HOST, 0))
            .and_then(|l| l.local_addr())
            .map(|a| a.port())
            .unwrap_or(DEV_BACKEND_PORT)
    }
}

/// 定位 onedir 后端可执行文件：resources/backend/python-backend[.exe]。
/// 开发模式回退到 src-tauri/backend-dist（PyInstaller 的输出目录）。
fn backend_exe(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let exe = if cfg!(windows) { "python-backend.exe" } else { "python-backend" };
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(res) = app.path().resource_dir() {
        candidates.push(res.join("backend-dist").join(exe));
    }
    candidates.push(
        PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("backend-dist")
            .join(exe),
    );
    candidates
        .iter()
        .find(|p| p.is_file())
        .cloned()
        .ok_or_else(|| {
            format!(
                "未找到后端可执行文件，请先运行 `npm run backend:build`。已查找：{:?}",
                candidates
            )
        })
}

fn spawn_backend(app: &tauri::AppHandle, port: u16) -> Result<Child, String> {
    let exe = backend_exe(app)?;
    let mut cmd = Command::new(&exe);
    cmd.env(BACKEND_PORT_ENV, port.to_string())
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONUNBUFFERED", "1")
        .current_dir(exe.parent().unwrap_or_else(|| std::path::Path::new(".")))
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    cmd.spawn().map_err(|e| format!("启动后端失败 ({}): {}", exe.display(), e))
}

/// 把子进程输出转发到本进程日志
fn forward_output(child: &mut Child) {
    if let Some(out) = child.stdout.take() {
        std::thread::spawn(move || {
            for line in BufReader::new(out).lines().map_while(Result::ok) {
                println!("[Backend STDOUT] {}", line);
            }
        });
    }
    if let Some(err) = child.stderr.take() {
        std::thread::spawn(move || {
            for line in BufReader::new(err).lines().map_while(Result::ok) {
                eprintln!("[Backend STDERR] {}", line);
            }
        });
    }
}

/// 在后台线程轮询端口，就绪后通知前端；不阻塞窗口创建。
fn wait_ready_in_background(app: tauri::AppHandle, port: u16) {
    std::thread::spawn(move || {
        let addr: SocketAddr = format!("{}:{}", BACKEND_HOST, port).parse().unwrap();
        let start = Instant::now();
        let mut ready = false;
        while start.elapsed() < READY_TIMEOUT {
            if TcpStream::connect_timeout(&addr, Duration::from_millis(200)).is_ok() {
                ready = true;
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        if ready {
            println!("[Backend] Flask 服务已就绪 ({}), 用时 {:.1}s", addr, start.elapsed().as_secs_f32());
        } else {
            eprintln!(
                "[Backend] 等待 Flask 服务超时({}s)，请检查后端日志",
                READY_TIMEOUT.as_secs()
            );
        }
        let state: State<Backend> = app.state();
        *state.ready.lock().unwrap() = ready;
        let _ = app.emit(EVENT_BACKEND_READY, ready);
    });
}

/// 关闭后端前先通知它一声（跟单运行中会发「已退出」短信）。最多等 6 秒，失败 / 超时都不影响退出。
/// 后端是被强杀的（Windows 上 Python 捕获不到终止信号），所以必须由壳在杀进程前显式调用。
fn notify_backend_shutdown(port: u16) {
    let addr: SocketAddr = match format!("{}:{}", BACKEND_HOST, port).parse() {
        Ok(a) => a,
        Err(_) => return,
    };
    let mut stream = match TcpStream::connect_timeout(&addr, Duration::from_millis(500)) {
        Ok(s) => s,
        Err(_) => return,
    };
    let _ = stream.set_read_timeout(Some(Duration::from_secs(6)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(2)));
    let req = format!(
        "POST /api/monitor/shutdown-notice HTTP/1.1\r\nHost: {}:{}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
        BACKEND_HOST, port
    );
    use std::io::{Read, Write};
    if stream.write_all(req.as_bytes()).is_ok() {
        let mut buf = [0u8; 256];
        let _ = stream.read(&mut buf); // 后端发完短信才会返回；读到响应或超时即继续
    }
}

/// 前端查询后端地址。端口在 setup 前已确定，所以总能立即返回。
#[tauri::command]
fn get_backend_url(state: State<Backend>) -> String {
    format!("http://{}:{}", BACKEND_HOST, state.port)
}

/// 前端查询后端是否已就绪（用于错过 backend-ready 事件时补查）。
#[tauri::command]
fn is_backend_ready(state: State<Backend>) -> bool {
    *state.ready.lock().unwrap()
}

/// 打开开发者工具
#[tauri::command]
fn open_devtools(window: tauri::WebviewWindow) {
    window.open_devtools();
}

/// 关闭开发者工具
#[tauri::command]
fn close_devtools(window: tauri::WebviewWindow) {
    window.close_devtools();
}

/// 切换开发者工具
#[tauri::command]
fn toggle_devtools(window: tauri::WebviewWindow) {
    if window.is_devtools_open() {
        window.close_devtools();
    } else {
        window.open_devtools();
    }
}

/// 把前端导出的文件内容写入用户在「另存为」对话框里选定的路径。
#[tauri::command]
fn save_file(path: String, data: Vec<u8>) -> Result<(), String> {
    std::fs::write(&path, data).map_err(|e| format!("写入文件失败: {}", e))
}

/// 让 Rust 直接从本机后端把文件流式下载到用户选定的路径（用于体积很大的导出包）。
/// 前端不能把几百 MB 的 Blob 转成 JS 数组再经 IPC 传过来（会报「Invalid array length」或撑爆内存），
/// 所以这里只收一个后端相对路径（如 /api/backup/download?id=xxx），边读边写盘，内存占用恒定。
#[tauri::command]
fn download_to_file(state: State<Backend>, url_path: String, path: String) -> Result<u64, String> {
    use std::io::Write;

    if !url_path.starts_with("/api/") || url_path.contains(['\r', '\n', ' ']) {
        return Err("下载地址不合法".to_string());
    }
    let addr: SocketAddr = format!("{}:{}", BACKEND_HOST, state.port)
        .parse()
        .map_err(|_| "后端地址不合法".to_string())?;
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_secs(3))
        .map_err(|e| format!("连接后端失败: {}", e))?;
    let _ = stream.set_read_timeout(Some(Duration::from_secs(600)));
    let req = format!(
        "GET {} HTTP/1.1\r\nHost: {}:{}\r\nConnection: close\r\n\r\n",
        url_path, BACKEND_HOST, state.port
    );
    stream
        .write_all(req.as_bytes())
        .map_err(|e| format!("请求后端失败: {}", e))?;

    // 先读响应头（读到空行为止），剩余部分是正文
    let mut reader = BufReader::with_capacity(1024 * 1024, stream);
    let mut status_line = String::new();
    reader
        .read_line(&mut status_line)
        .map_err(|e| format!("读取后端响应失败: {}", e))?;
    if !status_line.contains(" 200 ") {
        return Err(format!("后端返回异常：{}", status_line.trim()));
    }
    let mut chunked = false;
    loop {
        let mut line = String::new();
        let n = reader
            .read_line(&mut line)
            .map_err(|e| format!("读取后端响应失败: {}", e))?;
        if n == 0 || line == "\r\n" || line == "\n" {
            break;
        }
        let lower = line.to_ascii_lowercase();
        if lower.starts_with("transfer-encoding:") && lower.contains("chunked") {
            chunked = true;
        }
    }
    if chunked {
        return Err("后端使用了分块传输，暂不支持".to_string());
    }

    let file = std::fs::File::create(&path).map_err(|e| format!("创建文件失败: {}", e))?;
    let mut out = std::io::BufWriter::with_capacity(1024 * 1024, file);
    let written = std::io::copy(&mut reader, &mut out).map_err(|e| {
        let _ = std::fs::remove_file(&path);
        format!("写入文件失败: {}", e)
    })?;
    out.flush().map_err(|e| format!("写入文件失败: {}", e))?;
    Ok(written)
}

fn main() {
    // 开发模式使用独立的 WebView2 用户数据目录，避免与已安装版本（同 identifier）
    // 共用目录而因浏览器参数不一致导致白屏。
    #[cfg(all(debug_assertions, windows))]
    {
        let dir = std::env::temp_dir().join("futures-quantitative-dev-webview2");
        std::env::set_var("WEBVIEW2_USER_DATA_FOLDER", dir);
    }

    bind_children_to_app_lifetime();

    let port = pick_port();

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(Backend {
            child: Mutex::new(None),
            port,
            ready: Mutex::new(false),
        })
        .setup(move |app| {
            println!("[Backend] 正在启动 Python 后端 (端口 {})...", port);
            let handle = app.handle().clone();
            match spawn_backend(&handle, port) {
                Ok(mut child) => {
                    forward_output(&mut child);
                    let state: State<Backend> = app.state();
                    *state.child.lock().unwrap() = Some(child);
                    wait_ready_in_background(handle, port);
                }
                Err(e) => eprintln!("[Backend] {}", e),
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_backend_url,
            is_backend_ready,
            open_devtools,
            close_devtools,
            toggle_devtools,
            save_file,
            download_to_file
        ])
        .build(tauri::generate_context!())
        .expect("Error while building Tauri application")
        .run(|app_handle, event| {
            // 应用退出时终止后端，避免残留 python-backend 进程占用端口
            if let tauri::RunEvent::Exit = event {
                let state: State<Backend> = app_handle.state();
                notify_backend_shutdown(state.port);
                let child = state.child.lock().unwrap().take();
                if let Some(mut child) = child {
                    let _ = child.kill();
                    let _ = child.wait();
                }
            }
        });
}
