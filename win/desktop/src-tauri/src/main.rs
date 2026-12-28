// 柠剪 v2 桌面外壳（第一阶段骨架）
// 退出规则：第一次退出请求 → 让页面落盘（最多 1.5 秒）→ 结束全部子进程（SIGTERM，0.8 秒后 SIGKILL）→ 无条件退出。最坏约 2.4 秒。
// 退出进行中再次请求（第二次 Cmd+Q / 再点关闭）→ 立即结束子进程并退出。
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[cfg(target_os = "macos")]
mod glass;
#[cfg(windows)]
mod glass_win;
mod proc;
mod service;

use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager, RunEvent, WindowEvent};

const SAVE_WAIT: Duration = Duration::from_millis(1500);
const TERM_GRACE: Duration = Duration::from_millis(800);

#[derive(Clone, Copy, PartialEq, Debug)]
enum Phase {
    Running,
    Closing,
    /// 页面正在问用户（有渲染任务，或有修改没存上）。再按一次 Cmd+Q 直接强退。
    Asking,
    Exiting,
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Ack {
    Saved,
    Busy,
}

struct Shell {
    phase: Mutex<Phase>,
    children: Mutex<Vec<Child>>,
    service: service::Service,
    ack: Mutex<Option<(u64, Ack)>>,
    ack_cv: Condvar,
    seq: Mutex<u64>,
    log: Mutex<Vec<String>>,
    t0: Instant,
}

impl Shell {
    fn note(&self, s: impl Into<String>) {
        let line = format!("{:>7.3}s {}", self.t0.elapsed().as_secs_f64(), s.into());
        eprintln!("[lemon] {line}");
        if let Ok(mut l) = self.log.lock() {
            l.push(line);
        }
    }
}

type ShellState = Arc<Shell>;

#[derive(Serialize, Clone)]
struct PrepareClose {
    v: u8,
    #[serde(rename = "requestId")]
    request_id: u64,
}

/// 结束全部子进程组：先请整组退出，宽限 0.8 秒，仍有成员的组强制结束，并回收组长（各系统的做法见 proc.rs）。
/// 按「组」判断而不是按组长判断：组长先退、孙进程还活着时也要收掉。
fn kill_children(shell: &Shell) {
    let mut kids = shell.children.lock().unwrap();
    let groups: Vec<u32> = kids.iter().map(|c| c.id()).collect();
    let reap = |kids: &mut Vec<Child>| {
        for c in kids.iter_mut() {
            let _ = c.try_wait();
        }
    };
    reap(&mut kids);
    for c in kids.iter_mut() {
        proc::ask_exit(c);
    }
    let deadline = Instant::now() + TERM_GRACE;
    while Instant::now() < deadline {
        reap(&mut kids);
        if groups.iter().all(|&pg| !proc::alive(pg)) {
            break;
        }
        std::thread::sleep(Duration::from_millis(25));
    }
    let mut forced = 0;
    for &pg in &groups {
        if proc::alive(pg) {
            proc::kill(pg);
            forced += 1;
        }
    }
    for c in kids.iter_mut() {
        let _ = c.wait();
    }
    let settle = Instant::now() + Duration::from_millis(300);
    while groups.iter().any(|&pg| proc::alive(pg)) && Instant::now() < settle {
        std::thread::sleep(Duration::from_millis(10));
    }
    let left = groups.iter().filter(|&&pg| proc::alive(pg)).count();
    let n = kids.len();
    groups.iter().for_each(|&pg| proc::forget(pg));
    kids.clear();
    drop(kids);
    shell.note(format!("children stopped: {n} groups, {forced} needed SIGKILL, {left} still alive"));
}

fn shutdown(app: &AppHandle, shell: &Shell, why: &str) {
    {
        let mut p = shell.phase.lock().unwrap();
        if *p == Phase::Exiting {
            return;
        }
        *p = Phase::Exiting;
    }
    shell.note(format!("shutdown: {why}"));
    kill_children(shell);
    shell.note("exit(0)");
    app.exit(0);
}

/// 所有退出入口（Cmd+Q、菜单退出、关窗、系统注销）都走这里。
fn request_quit(app: &AppHandle, shell: &ShellState, source: &str) {
    let phase = *shell.phase.lock().unwrap();
    match phase {
        Phase::Exiting => {}
        Phase::Closing | Phase::Asking => {
            shell.note(format!("second quit request ({source}) → force"));
            shutdown(app, shell, "forced by second request");
        }
        Phase::Running => {
            *shell.phase.lock().unwrap() = Phase::Closing;
            let id = {
                let mut s = shell.seq.lock().unwrap();
                *s += 1;
                *s
            };
            *shell.ack.lock().unwrap() = None;
            shell.note(format!("quit requested ({source}), asking page to save, id={id}"));
            let _ = app.emit("lemon://prepare-close", PrepareClose { v: 2, request_id: id });
            let app = app.clone();
            let shell = shell.clone();
            std::thread::spawn(move || {
                let guard = shell.ack.lock().unwrap();
                let (guard, _) = shell
                    .ack_cv
                    .wait_timeout_while(guard, SAVE_WAIT, |a| !matches!(a, Some((rid, _)) if *rid == id))
                    .unwrap();
                let ack = guard.and_then(|(rid, a)| (rid == id).then_some(a));
                drop(guard);
                if *shell.phase.lock().unwrap() != Phase::Closing {
                    return;
                }
                match ack {
                    Some(Ack::Saved) => shutdown(&app, &shell, "page saved"),
                    // 页面说有渲染任务在跑，或有修改没存上：由页面问用户一次，再调用 quit_now 或 quit_cancel。
                    Some(Ack::Busy) => {
                        *shell.phase.lock().unwrap() = Phase::Asking;
                        shell.note("page asks the user before quitting");
                    }
                    // 页面没回应（卡死、崩溃）：草稿本来就是原子写入，直接退出。
                    None => shutdown(&app, &shell, "page did not answer in 1.5s"),
                }
            });
        }
    }
}

#[tauri::command]
fn close_ack(request_id: u64, result: String, shell: tauri::State<ShellState>) {
    let a = if result == "busy" { Ack::Busy } else { Ack::Saved };
    shell.note(format!("page ack id={request_id} result={result}"));
    *shell.ack.lock().unwrap() = Some((request_id, a));
    shell.ack_cv.notify_all();
}

/// 用户在页面确认「取消任务并退出」。
#[tauri::command]
fn quit_now(app: AppHandle, shell: tauri::State<ShellState>) {
    let s = shell.inner().clone();
    std::thread::spawn(move || shutdown(&app, &s, "user confirmed quit"));
}

/// 用户在页面选「先不退出」。
#[tauri::command]
fn quit_cancel(shell: tauri::State<ShellState>) {
    let mut p = shell.phase.lock().unwrap();
    if *p == Phase::Asking {
        *p = Phase::Running;
        drop(p);
        shell.note("quit cancelled by user");
    }
}

/// 测试用：起一个子进程，模拟后续的 Python 管线或 FFmpeg。stubborn=true 时忽略 SIGTERM。
#[tauri::command]
/// orphan=true：组长立刻退出，只留一个孙进程在组里（模拟 Python 先退、FFmpeg 还在）。
fn spawn_test_child(stubborn: bool, orphan: Option<bool>, shell: tauri::State<ShellState>) -> Result<u32, String> {
    if selftest_flags().is_empty() {
        return Err("只在自动测试时可用".into());
    }
    let script = match (stubborn, orphan.unwrap_or(false)) {
        (true, true) => "(trap '' TERM; while :; do sleep 1; done) & exit 0",
        (false, true) => "(while :; do sleep 1; done) & exit 0",
        (true, false) => "trap '' TERM; while :; do sleep 1; done",
        (false, false) => "while :; do sleep 1; done",
    };
    let mut cmd = Command::new("/bin/sh");
    cmd.args(["-c", script]).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    let child = proc::spawn(&mut cmd).map_err(|e| e.to_string())?;
    let pid = child.id();
    shell.children.lock().unwrap().push(child);
    shell.note(format!("spawned test child pid={pid} stubborn={stubborn}"));
    Ok(pid)
}

#[derive(Serialize)]
struct Wallpaper {
    ok: bool,
    path: Option<String>,
    luma: Option<f64>,
    sat: Option<f64>,
    reason: Option<String>,
}

// ---- 壁纸亮度/饱和度：原生调用，不弹授权 ----
// 路径：NSWorkspace.desktopImageURL(for: mainScreen)（公开接口，主线程取）。
// 解码：ImageIO 直接出 64px 缩略图，再画进 32×32 位图取平均（后台线程，不占主线程）。
// 壁纸位于受保护目录（桌面、文稿、下载、其他 App 容器、照片图库）时不读，返回兜底，避免弹「访问文件夹」授权。
#[cfg(target_os = "macos")]
mod wp {
    use std::ffi::c_void;
    type Ref = *const c_void;
    #[repr(C)] #[derive(Clone, Copy)] struct Pt { x: f64, y: f64 }
    #[repr(C)] #[derive(Clone, Copy)] struct Sz { w: f64, h: f64 }
    #[repr(C)] #[derive(Clone, Copy)] struct Rect { o: Pt, s: Sz }
    #[link(name = "CoreFoundation", kind = "framework")]
    extern "C" {
        fn CFURLCreateFromFileSystemRepresentation(a: Ref, buf: *const u8, len: isize, dir: u8) -> Ref;
        fn CFNumberCreate(a: Ref, t: isize, v: *const c_void) -> Ref;
        fn CFDictionaryCreate(a: Ref, k: *const Ref, v: *const Ref, n: isize, kcb: Ref, vcb: Ref) -> Ref;
        fn CFRelease(p: Ref);
        static kCFBooleanTrue: Ref;
        static kCFTypeDictionaryKeyCallBacks: c_void;
        static kCFTypeDictionaryValueCallBacks: c_void;
    }
    #[link(name = "ImageIO", kind = "framework")]
    extern "C" {
        fn CGImageSourceCreateWithURL(url: Ref, opts: Ref) -> Ref;
        fn CGImageSourceCreateThumbnailAtIndex(src: Ref, i: usize, opts: Ref) -> Ref;
        static kCGImageSourceCreateThumbnailFromImageAlways: Ref;
        static kCGImageSourceThumbnailMaxPixelSize: Ref;
    }
    #[link(name = "CoreGraphics", kind = "framework")]
    extern "C" {
        fn CGColorSpaceCreateDeviceRGB() -> Ref;
        fn CGBitmapContextCreate(d: *mut c_void, w: usize, h: usize, bpc: usize, bpr: usize, cs: Ref, info: u32) -> Ref;
        fn CGContextDrawImage(c: Ref, r: Rect, img: Ref);
        fn CGContextRelease(c: Ref);
        fn CGColorSpaceRelease(c: Ref);
        fn CGImageRelease(i: Ref);
    }

    /// 主线程调用：当前主屏壁纸文件路径。
    pub fn current_path() -> Option<String> {
        use objc2::runtime::AnyObject;
        use objc2::{class, msg_send};
        unsafe {
            let ws: *mut AnyObject = msg_send![class!(NSWorkspace), sharedWorkspace];
            let scr: *mut AnyObject = msg_send![class!(NSScreen), mainScreen];
            if ws.is_null() || scr.is_null() { return None; }
            let url: *mut AnyObject = msg_send![ws, desktopImageURLForScreen: scr];
            if url.is_null() { return None; }
            let path: *mut AnyObject = msg_send![url, path];
            if path.is_null() { return None; }
            let c: *const std::ffi::c_char = msg_send![path, UTF8String];
            if c.is_null() { return None; }
            Some(std::ffi::CStr::from_ptr(c).to_string_lossy().into_owned())
        }
    }

    pub fn protected(path: &str) -> bool {
        let home = std::env::var("HOME").unwrap_or_default();
        if home.is_empty() || !path.starts_with(&home) { return false; }
        ["/Desktop/", "/Documents/", "/Downloads/", "/Library/Containers/", "/Library/Group Containers/", "/Pictures/Photos Library"]
            .iter().any(|b| path.contains(b))
    }

    /// 任意线程：返回 (平均亮度, 平均饱和度)，0..1。
    pub fn stats(path: &str) -> Option<(f64, f64)> {
        unsafe {
            let url = CFURLCreateFromFileSystemRepresentation(std::ptr::null(), path.as_ptr(), path.len() as isize, 0);
            if url.is_null() { return None; }
            let px: i32 = 64;
            let num = CFNumberCreate(std::ptr::null(), 3, &px as *const i32 as *const c_void);
            let keys = [kCGImageSourceCreateThumbnailFromImageAlways, kCGImageSourceThumbnailMaxPixelSize];
            let vals = [kCFBooleanTrue, num];
            let opts = CFDictionaryCreate(std::ptr::null(), keys.as_ptr(), vals.as_ptr(), 2,
                &kCFTypeDictionaryKeyCallBacks as *const c_void, &kCFTypeDictionaryValueCallBacks as *const c_void);
            let src = CGImageSourceCreateWithURL(url, std::ptr::null());
            let img = if src.is_null() { std::ptr::null() } else { CGImageSourceCreateThumbnailAtIndex(src, 0, opts) };
            let out = if img.is_null() { None } else {
                const N: usize = 32;
                let mut buf = vec![0u8; N * N * 4];
                let cs = CGColorSpaceCreateDeviceRGB();
                let ctx = CGBitmapContextCreate(buf.as_mut_ptr() as *mut c_void, N, N, 8, N * 4, cs, 1 /* premultipliedLast */);
                CGContextDrawImage(ctx, Rect { o: Pt { x: 0.0, y: 0.0 }, s: Sz { w: N as f64, h: N as f64 } }, img);
                CGContextRelease(ctx);
                CGColorSpaceRelease(cs);
                CGImageRelease(img);
                let (mut l, mut s) = (0.0, 0.0);
                for p in buf.chunks_exact(4) {
                    let (r, g, b) = (p[0] as f64 / 255.0, p[1] as f64 / 255.0, p[2] as f64 / 255.0);
                    l += 0.2126 * r + 0.7152 * g + 0.0722 * b;
                    let (mx, mn) = (r.max(g).max(b), r.min(g).min(b));
                    if mx > 0.0 { s += (mx - mn) / mx; }
                }
                Some((l / (N * N) as f64, s / (N * N) as f64))
            };
            if !src.is_null() { CFRelease(src); }
            CFRelease(opts); CFRelease(num); CFRelease(url);
            out
        }
    }
}

#[cfg(target_os = "macos")]
/// 页面就绪后异步调用：主线程只取路径（微秒级），解码在后台线程。
#[tauri::command]
async fn wallpaper_stats(app: AppHandle, shell: tauri::State<'_, ShellState>) -> Result<Wallpaper, String> {
    let t = Instant::now();
    let (tx, rx) = std::sync::mpsc::channel();
    app.run_on_main_thread(move || { let _ = tx.send(wp::current_path()); }).map_err(|e| e.to_string())?;
    let path = rx.recv_timeout(Duration::from_secs(2)).ok().flatten();
    let fail = |r: &str| Wallpaper { ok: false, path: None, luma: None, sat: None, reason: Some(r.into()) };
    let Some(path) = path else { return Ok(fail("no-url")) };
    if wp::protected(&path) { return Ok(fail("protected-folder")) }
    let p2 = path.clone();
    let st = tauri::async_runtime::spawn_blocking(move || wp::stats(&p2)).await.map_err(|e| e.to_string())?;
    shell.note(format!("wallpaper read in {}ms", t.elapsed().as_millis()));
    Ok(match st {
        Some((l, s)) => Wallpaper { ok: true, path: Some(path), luma: Some(l), sat: Some(s), reason: None },
        None => fail("decode"),
    })
}

/// Windows 版窗口是实底，不透出壁纸，不用读。
#[cfg(not(target_os = "macos"))]
#[tauri::command]
fn wallpaper_stats() -> Wallpaper {
    Wallpaper { ok: false, path: None, luma: None, sat: None, reason: Some("unsupported".into()) }
}

#[cfg(target_os = "macos")]
/// 系统设置里的「降低透明度」。网页引擎不提供这一项，只能问系统。同步命令，在主线程上执行。
#[tauri::command]
fn reduce_transparency() -> bool {
    let Some(cls) = objc2::runtime::AnyClass::get(c"NSWorkspace") else { return false };
    unsafe {
        let ws: *mut objc2::runtime::AnyObject = objc2::msg_send![cls, sharedWorkspace];
        !ws.is_null() && objc2::msg_send![ws, accessibilityDisplayShouldReduceTransparency]
    }
}

#[cfg(not(target_os = "macos"))]
#[tauri::command]
fn reduce_transparency() -> bool {
    #[cfg(windows)]
    return glass_win::transparency_off();
    #[cfg(not(windows))]
    false
}

#[cfg(target_os = "macos")]
/// 毛玻璃贴上了没有；没贴上页面就用实底。同步命令，在主线程上执行。
#[tauri::command]
fn glass_ready(app: AppHandle, shell: tauri::State<ShellState>) -> bool {
    let ok = app.get_webview_window("main").and_then(|w| w.ns_window().ok()).is_some_and(|w| unsafe { glass::ready(w.cast()) });
    if !ok { shell.note("glass missing, page falls back to opaque"); }
    ok
}

/// Windows：整窗亚克力设上了没有。系统不够新就没有，页面用实底。
#[cfg(not(target_os = "macos"))]
#[tauri::command]
fn glass_ready(app: AppHandle) -> bool {
    #[cfg(windows)]
    return app.get_webview_window("main").and_then(|w| w.hwnd().ok()).is_some_and(|h| glass_win::ready(h.0));
    #[cfg(not(windows))]
    { let _ = app; false }
}

/// 首页各块面板的位置，外壳在后面垫毛玻璃。返回垫好没有。同步命令，在主线程上执行。
#[cfg(target_os = "macos")]
#[tauri::command]
fn glass_panels(panels: Vec<[f64; 4]>, width: f64, app: AppHandle) -> bool {
    app.get_webview_window("main").and_then(|w| w.ns_window().ok()).is_some_and(|w| unsafe { glass::panels(w.cast(), &panels, width) })
}

/// Windows 做不到逐块垫，永远答 false，页面就用「整窗材质 + 半透明面板」；这里只让材质跟上深浅色。
#[cfg(not(target_os = "macos"))]
#[tauri::command]
fn glass_panels(dark: bool, app: AppHandle) -> bool {
    #[cfg(windows)]
    if let Some(h) = app.get_webview_window("main").and_then(|w| w.hwnd().ok()) {
        glass_win::set_dark(h.0, dark);
    }
    #[cfg(not(windows))]
    let _ = (dark, app);
    false
}

/// 自动化测试开关，例：LEMON_SELFTEST="children=3,stubborn=1,hang=1"。未设置时返回空串。
#[tauri::command]
fn selftest_flags() -> String {
    std::env::var("LEMON_SELFTEST").unwrap_or_default()
}

/// 页面首屏画出后调用。stage 例：first-paint。
// ---- 原生骨架窗：网页还没起来时先让用户看到窗口 ----
// WebKit 加载网页时主进程要先向字体服务登记字体（registerUserInstalledFonts），主线程被挡住、窗口画不出来。
// 所以在建网页之前，先用纯原生视图画一个不含文字的毛玻璃骨架窗，并立刻提交给系统合成；
// 页面首帧画出后关掉它。骨架窗不设标题、不放文字，不碰字体。
#[cfg(target_os = "macos")]
mod splash {
    use objc2::encode::{Encode, Encoding};
    use objc2::runtime::{AnyClass, AnyObject};
    use objc2::msg_send;

    #[repr(C)] #[derive(Clone, Copy)] pub struct P { x: f64, y: f64 }
    #[repr(C)] #[derive(Clone, Copy)] pub struct S { w: f64, h: f64 }
    #[repr(C)] #[derive(Clone, Copy)] pub struct R { o: P, s: S }
    unsafe impl Encode for P { const ENCODING: Encoding = Encoding::Struct("CGPoint", &[f64::ENCODING, f64::ENCODING]); }
    unsafe impl Encode for S { const ENCODING: Encoding = Encoding::Struct("CGSize", &[f64::ENCODING, f64::ENCODING]); }
    unsafe impl Encode for R { const ENCODING: Encoding = Encoding::Struct("CGRect", &[P::ENCODING, S::ENCODING]); }
    fn rect(x: f64, y: f64, w: f64, h: f64) -> R { R { o: P { x, y }, s: S { w, h } } }

    static WIN: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

    unsafe fn cls(n: &std::ffi::CStr) -> &'static AnyClass { AnyClass::get(n).expect("AppKit class") }

    unsafe fn tint(parent: *mut AnyObject, frame: R, r: f64, g: f64, b: f64, alpha: f64) {
        let v: *mut AnyObject = msg_send![cls(c"NSView"), alloc];
        let v: *mut AnyObject = msg_send![v, initWithFrame: frame];
        let _: () = msg_send![v, setWantsLayer: true];
        let layer: *mut AnyObject = msg_send![v, layer];
        let color: *mut AnyObject = msg_send![cls(c"NSColor"), colorWithSRGBRed: r, green: g, blue: b, alpha: alpha];
        let cg: *mut std::ffi::c_void = msg_send![color, CGColor];
        let _: () = msg_send![layer, setBackgroundColor: cg];
        let _: () = msg_send![parent, addSubview: v];
    }

    /// 必须在主线程调用。
    pub unsafe fn show(w: f64, h: f64) {
        let frame = rect(0.0, 0.0, w, h);
        let win: *mut AnyObject = msg_send![cls(c"NSWindow"), alloc];
        // 0 = 无边框；不设标题（设标题也会等字体）
        let win: *mut AnyObject = msg_send![win, initWithContentRect: frame, styleMask: 0usize, backing: 2usize, defer: false];
        let _: () = msg_send![win, setReleasedWhenClosed: false];
        let _: () = msg_send![win, setOpaque: false];
        let clear: *mut AnyObject = msg_send![cls(c"NSColor"), clearColor];
        let _: () = msg_send![win, setBackgroundColor: clear];
        let _: () = msg_send![win, setHasShadow: true];
        let fx: *mut AnyObject = msg_send![cls(c"NSVisualEffectView"), alloc];
        let fx: *mut AnyObject = msg_send![fx, initWithFrame: frame];
        let _: () = msg_send![fx, setMaterial: crate::glass::MATERIAL]; // HUD 面板，和主窗口一致
        let _: () = msg_send![fx, setBlendingMode: 0isize];   // behindWindow
        let _: () = msg_send![fx, setState: 1isize];          // active
        let _: () = msg_send![fx, setWantsLayer: true];
        let layer: *mut AnyObject = msg_send![fx, layer];
        let _: () = msg_send![layer, setCornerRadius: 12f64];
        let _: () = msg_send![layer, setMasksToBounds: true];
        // 只铺一层首页底色，不画骨架：页面接手后先放 logo 开场，前面不能闪出别的东西。
        // 颜色同 tokens.css 首页的 --scene 和 app.css 开场的 --scene-a；这里只能跟系统深浅色
        let look: *mut AnyObject = msg_send![fx, effectiveAppearance];
        let name: *mut AnyObject = msg_send![look, name];
        let key: *mut AnyObject = msg_send![cls(c"NSString"), stringWithUTF8String: c"Dark".as_ptr()];
        let dark: objc2::runtime::Bool = msg_send![name, containsString: key];
        let (r, g, b) = if dark.as_bool() { (18.0, 16.0, 12.0) } else { (246.0, 247.0, 239.0) };
        tint(fx, frame, r / 255.0, g / 255.0, b / 255.0, 0.72);
        let _: () = msg_send![win, setContentView: fx];
        let _: () = msg_send![win, center];
        let _: () = msg_send![win, orderFrontRegardless];
        let _: () = msg_send![win, display];
        // 立刻提交给系统合成，不等这一轮事件循环结束（随后主线程会被 WebKit 挡住）
        let _: () = msg_send![cls(c"CATransaction"), flush];
        WIN.store(win as usize, std::sync::atomic::Ordering::SeqCst);
    }

    /// 主窗口建好后调用：把骨架窗压在主窗口之上（浮动层级），直到页面就绪再撤。
    pub unsafe fn keep_on_top() {
        let w = WIN.load(std::sync::atomic::Ordering::SeqCst) as *mut AnyObject;
        if !w.is_null() {
            let _: () = msg_send![w, setLevel: 3isize]; // NSFloatingWindowLevel
            let _: () = msg_send![w, orderFrontRegardless];
            let _: () = msg_send![cls(c"CATransaction"), flush];
        }
    }

    /// 必须在主线程调用。
    pub unsafe fn close() {
        let w = WIN.swap(0, std::sync::atomic::Ordering::SeqCst) as *mut AnyObject;
        if !w.is_null() {
            let _: () = msg_send![w, orderOut: std::ptr::null::<AnyObject>()];
            let _: () = msg_send![w, close];
            let _: () = msg_send![w, release];
        }
    }
}

// ---- 先出窗口：标题栏延后到字体就绪 ----
// 本机实测：带标题栏的 NSWindow 一建就要等系统字体服务（关闭/最小化按钮要字体），
// fontd 状态不好时一次要等 2 秒以上，而且网页进程也要再等一次，两次是排队的。
// 窗口标题哪怕在无边框窗口上也会建文本框、等字体，所以启动时标题留空。
// 做法：窗口先无边框（不碰字体，0.1 秒级出现，毛玻璃 + 网页骨架），网页先去等字体；
// 首帧画出后，后台线程预热本进程字体，热好后再把红绿灯标题栏加回来，这一步不再阻塞主线程。
#[cfg(target_os = "macos")]
mod fontwarm {
    use std::ffi::c_void;
    #[link(name = "CoreText", kind = "framework")]
    extern "C" {
        fn CTFontCreateUIFontForLanguage(ui_type: u32, size: f64, language: *const c_void) -> *const c_void;
    }
    #[link(name = "CoreFoundation", kind = "framework")]
    extern "C" {
        fn CFRelease(cf: *const c_void);
    }
    /// 触发本进程和 fontd 的握手（进程内只做一次），返回后主线程再用字体不会卡。
    pub fn warm() {
        unsafe {
            let f = CTFontCreateUIFontForLanguage(2 /* kCTFontUIFontSystem */, 13.0, std::ptr::null());
            if !f.is_null() { CFRelease(f) }
        }
    }
}

#[cfg(target_os = "macos")]
static TITLEBAR_STARTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

#[cfg(target_os = "macos")]
fn restore_titlebar_after_fonts(app: AppHandle, shell: ShellState) {
    if TITLEBAR_STARTED.swap(true, std::sync::atomic::Ordering::SeqCst) {
        return;
    }
    std::thread::spawn(move || {
        let t = Instant::now();
        fontwarm::warm();
        shell.note(format!("fonts warm in {}ms", t.elapsed().as_millis()));
        let Some(win) = app.get_webview_window("main") else { return };
        let s2 = shell.clone();
        let w2 = win.clone();
        let _ = win.run_on_main_thread(move || {
            let t = Instant::now();
            let _ = w2.set_decorations(true);
            let _ = w2.set_title_bar_style(tauri::TitleBarStyle::Overlay);
            if let Ok(ns) = w2.ns_window() {
                unsafe {
                    let ns = ns as *mut objc2::runtime::AnyObject;
                    let _: () = objc2::msg_send![ns, setTitleVisibility: 1isize]; // NSWindowTitleHidden
                    // 启动时标题留空：设标题也要等字体（实测空标题 0.18s、非空 16.6s）。
                    // 放在最后：前几步会让按钮回到系统默认位置，tao 设完标题会按 trafficLightPosition 重新摆好
                    let _ = w2.set_title("柠剪");
                    let mask: usize = objc2::msg_send![ns, styleMask];
                    s2.note(format!("titlebar restored in {}ms, styleMask={mask:#x}", t.elapsed().as_millis()));
                }
            }
        });
    });
}

/// 页面能看了：Mac 撤掉骨架窗；Windows 的主窗口建好时是藏着的（免得先闪一下白底），这时才显示。
fn reveal(app: &AppHandle) {
    #[cfg(target_os = "macos")]
    let _ = app.run_on_main_thread(|| unsafe { splash::close() });
    #[cfg(not(target_os = "macos"))]
    if let Some(w) = app.get_webview_window("main") {
        if !w.is_visible().unwrap_or(false) {
            let _ = w.show();
            let _ = w.set_focus();
        }
    }
}

#[tauri::command]
fn page_ready(stage: Option<String>, app: AppHandle, shell: tauri::State<ShellState>) {
    match stage.as_deref() {
        None | Some("first-paint") => {
            shell.note("page ready");
            reveal(&app);
            #[cfg(target_os = "macos")]
            restore_titlebar_after_fonts(app, shell.inner().clone());
        }
        Some(s) => shell.note(format!("page mark: {s}")),
    }
}

/// 测试脚本传入启动时刻（epoch 毫秒），记录「启动命令 → 进入 main」的耗时。
fn since_launch_ms() -> Option<i64> {
    let t: i64 = std::env::var("LEMON_LAUNCH_MS").ok()?.parse().ok()?;
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).ok()?.as_millis() as i64;
    Some(now - t)
}

// ---- macOS：接管 NSApplication 的 applicationShouldTerminate: ----
// tao 0.38 没实现这个回调，Cmd+Q、程序坞「退出」、AppleScript quit 会直接结束进程、跳过保存。
// 启动时给 tao 的 AppDelegate 类补上该方法：未进入 Exiting 时返回 Cancel 并走 request_quit。
// tao 自己退出用的是 NSApp.stop，不经过 terminate，所以不会被这里拦住。
#[cfg(target_os = "macos")]
static QUIT_CTX: std::sync::OnceLock<(AppHandle, ShellState)> = std::sync::OnceLock::new();

#[cfg(target_os = "macos")]
extern "C-unwind" fn should_terminate(
    _this: *mut objc2::runtime::AnyObject,
    _sel: objc2::runtime::Sel,
    _sender: *mut objc2::runtime::AnyObject,
) -> usize {
    const CANCEL: usize = 0;
    const NOW: usize = 1;
    let Some((app, shell)) = QUIT_CTX.get() else { return NOW };
    if *shell.phase.lock().unwrap() == Phase::Exiting {
        return NOW;
    }
    request_quit(app, shell, "system terminate (Cmd+Q / Dock / AppleEvent)");
    CANCEL
}

#[cfg(target_os = "macos")]
fn install_terminate_hook(app: &AppHandle, shell: &ShellState) -> Result<(), String> {
    let _ = QUIT_CTX.set((app.clone(), shell.clone()));
    let cls = objc2::runtime::AnyClass::get(c"TaoAppDelegateParent").ok_or("TaoAppDelegateParent not found")?;
    let sel = objc2::sel!(applicationShouldTerminate:);
    let imp: objc2::runtime::Imp = unsafe {
        std::mem::transmute::<
            extern "C-unwind" fn(*mut objc2::runtime::AnyObject, objc2::runtime::Sel, *mut objc2::runtime::AnyObject) -> usize,
            objc2::runtime::Imp,
        >(should_terminate)
    };
    let added = unsafe {
        objc2::ffi::class_addMethod(cls as *const _ as *mut _, sel, imp, c"Q@:@".as_ptr())
    };
    if added.as_bool() { Ok(()) } else { Err("class_addMethod refused (method already exists?)".into()) }
}

fn main() {
    let shell: ShellState = Arc::new(Shell {
        phase: Mutex::new(Phase::Running),
        children: Mutex::new(Vec::new()),
        service: service::Service::new(),
        ack: Mutex::new(None),
        ack_cv: Condvar::new(),
        seq: Mutex::new(0),
        log: Mutex::new(Vec::new()),
        t0: Instant::now(),
    });
    if let Some(ms) = since_launch_ms() {
        shell.note(format!("main entered, {ms}ms after launch command"));
    }
    #[cfg(target_os = "macos")]
    {
        let s = shell.clone();
        std::thread::spawn(move || {
            let t = Instant::now();
            fontwarm::warm();
            s.note(format!("early font warm-up done in {}ms", t.elapsed().as_millis()));
        });
    }

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(shell.clone())
        .register_asynchronous_uri_scheme_protocol("lemon-video", |ctx, req, done| {
            let shell = ctx.app_handle().state::<ShellState>().inner().clone();
            service::video(ctx.app_handle().clone(), shell, req, done);
        })
        .register_asynchronous_uri_scheme_protocol("lemon-thumb", |ctx, req, done| {
            let shell = ctx.app_handle().state::<ShellState>().inner().clone();
            service::thumb(ctx.app_handle().clone(), shell, req, done);
        })
        .setup({
            let shell = shell.clone();
            move |app| {
                #[cfg(target_os = "macos")]
                {
                    unsafe { splash::show(1280.0, 800.0) };
                    shell.note("setup: splash visible");
                    match install_terminate_hook(app.handle(), &shell) {
                        Ok(()) => shell.note("terminate hook installed"),
                        Err(e) => shell.note(format!("terminate hook FAILED: {e}")),
                    }
                }
                // 主窗口在骨架窗之后才建：建网页时主线程会等字体服务
                let cfg = app.config().app.windows.iter().find(|w| w.label == "main").cloned().ok_or("no main window config")?;
                // 配置里写的是实色窗口；系统够新才换成透明窗口加亚克力，标题栏和边框仍是系统自己的
                #[cfg(windows)]
                let cfg = if glass_win::supported() {
                    tauri::utils::config::WindowConfig {
                        transparent: true,
                        background_color: None,
                        window_effects: Some(tauri::utils::config::WindowEffectsConfig { effects: vec![tauri::utils::WindowEffect::Acrylic], ..Default::default() }),
                        ..cfg
                    }
                } else { cfg };
                tauri::WebviewWindowBuilder::from_config(app.handle(), &cfg)?.build()?;
                #[cfg(target_os = "macos")]
                unsafe { splash::keep_on_top() };
                shell.note("main window built");
                service::start(app.handle().clone(), shell.clone()); // 后台线程，不挡首屏
                // 兜底：页面 10 秒还没画出首帧（例如系统暂停了被遮挡窗口的动画帧），也撤掉骨架窗（Windows：把窗口显示出来）
                let h = app.handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_secs(10));
                    reveal(&h);
                });
                Ok(())
            }
        })
        .invoke_handler(tauri::generate_handler![
            close_ack,
            quit_now,
            quit_cancel,
            service::words_get,
            service::words_save,
            service::project_archive,
            service::project_restore,
            service::model_get,
            service::model_test,
            service::model_save,
            service::draft_get,
            service::draft_put,
            service::projects_get,
            service::segments_get,
            service::segment_audio,
            service::templates_get,
            service::project_create,
            service::job_get,
            service::job_start,
            service::job_resume,
            service::preview_get,
            service::edit_command,
            service::edit_undo,
            service::draft_apply,
            service::video_export,
            service::reveal_export,
            service::service_status,
            service::service_retry,
            spawn_test_child,
            wallpaper_stats,
            selftest_flags,
            page_ready,
            reduce_transparency,
            glass_ready,
            glass_panels
        ])
        .build(tauri::generate_context!())
        .expect("failed to build app");

    app.run(move |handle, event| match event {
        RunEvent::ExitRequested { api, code, .. } => {
            // code 为 Some 表示我们自己调用了 exit()，放行；否则是 Cmd+Q / 菜单 / 系统发起。
            if code.is_none() {
                api.prevent_exit();
                request_quit(handle, &shell, "app quit");
            }
        }
        RunEvent::WindowEvent { event: WindowEvent::CloseRequested { api, .. }, .. } => {
            // 单窗口应用：关窗等于退出，同一条流程。
            api.prevent_close();
            request_quit(handle, &shell, "window close");
        }
        RunEvent::Exit => {
            // 兜底：任何路径到这里都再清一遍子进程。
            kill_children(&shell);
            flush_log(&shell);
        }
        _ => {}
    });
}

/// 设了 LEMON_EXIT_LOG 时把退出过程写到文件，供自动化退出测试核对。
fn flush_log(shell: &Shell) {
    if let Ok(path) = std::env::var("LEMON_EXIT_LOG") {
        if let Ok(l) = shell.log.lock() {
            let _ = std::fs::write(path, l.join("\n") + "\n");
        }
    }
}
