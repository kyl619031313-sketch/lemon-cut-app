// 本地 Python 服务：启动、就绪握手、异常重启、草稿转发。
// 约定见《柠剪v2-外壳与草稿接口-v1》。凭证只留在本模块内存里：不进日志、不给页面、不写文件。
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager};

use crate::{proc, Phase, ShellState};

const READY_WAIT: Duration = Duration::from_secs(10);
const HTTP_WAIT: Duration = Duration::from_secs(5);
/// 新建和导出可能要复制整条视频，等久一点
const COPY_WAIT: Duration = Duration::from_secs(180);
/// 播放时每次最多取这么多，拖到哪取到哪
const VIDEO_CHUNK: u64 = 4 * 1024 * 1024;
const MAX_RESTARTS: u32 = 3;
const MAX_LINE: u64 = 64 * 1024;

/// 服务在哪：先看环境变量（测试用），再看应用数据目录下的 service.json。
/// 仓库里不写死任何人的本机路径；安装包里的服务位置等「首次使用下载 Python」定了再接。
#[derive(Deserialize, Clone)]
#[serde(rename_all = "camelCase")]
struct Config {
    #[serde(default = "default_python")]
    python: PathBuf,
    script: PathBuf,
    data_dir: Option<PathBuf>,
    registry: Option<PathBuf>,
}

fn default_python() -> PathBuf {
    if cfg!(windows) { "python".into() } else { "/usr/bin/python3".into() }
}

#[derive(Clone)]
struct Endpoint {
    port: u16,
    token: String,
}

/// 页面能看到的状态。state：starting / ready / stopped / unconfigured / failed。
#[derive(Serialize, Clone)]
pub struct Status {
    state: &'static str,
    msg: String,
}

pub struct Service {
    status: Mutex<Status>,
    endpoint: Mutex<Option<Endpoint>>,
    /// 有没有管理线程在跑，避免重复点「重试」时起两个服务。
    managed: Mutex<bool>,
    /// 最近一次导出的文件。只留在外壳里，页面拿不到路径，也不能指定要显示哪个文件。
    exported: Mutex<Option<PathBuf>>,
}

impl Service {
    pub fn new() -> Self {
        Self {
            status: Mutex::new(Status { state: "starting", msg: String::new() }),
            endpoint: Mutex::new(None),
            managed: Mutex::new(false),
            exported: Mutex::new(None),
        }
    }
}

fn load_config(app: &AppHandle) -> Result<Option<Config>, String> {
    // Windows 的 AppData\Roaming 可能随账号漫游到别的电脑，工程里有整条视频，放 AppData\Local
    let base = if cfg!(windows) { app.path().app_local_data_dir() } else { app.path().app_data_dir() }.map_err(|e| e.to_string())?;
    let env = |k: &str| std::env::var_os(k).filter(|v| !v.is_empty()).map(PathBuf::from);
    let mut cfg = if let Some(script) = env("LEMON_SERVICE") {
        Config {
            python: env("LEMON_PYTHON").unwrap_or_else(default_python),
            script,
            data_dir: env("LEMON_DATA_DIR"),
            registry: env("LEMON_REGISTRY"),
        }
    } else {
        match std::fs::read(base.join("service.json")) {
            Ok(raw) => serde_json::from_slice(&raw).map_err(|e| format!("service.json 写错了：{e}"))?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => match bundled(app) {
                Some(c) => c,
                None => return Ok(None),
            },
            Err(e) => return Err(format!("读不到 service.json：{e}")),
        }
    };
    cfg.data_dir.get_or_insert_with(|| base.join("drafts"));
    Ok(Some(cfg))
}

/// Windows 安装包自带的服务：安装目录\engine 里有 python 和 start.py。Mac 包暂时不带，仍靠 service.json。
fn bundled(app: &AppHandle) -> Option<Config> {
    if !cfg!(windows) {
        return None;
    }
    let engine = app.path().resource_dir().ok()?.join("engine");
    // 系统给的安装目录可能带 \\?\ 前缀，Python 和 FFmpeg 的部分环节不认
    let engine = PathBuf::from(engine.to_string_lossy().trim_start_matches(r"\\?\"));
    let (python, script) = (engine.join(r"python\python.exe"), engine.join("start.py"));
    (python.is_file() && script.is_file()).then_some(Config { python, script, data_dir: None, registry: None })
}

fn set_status(app: &AppHandle, shell: &ShellState, state: &'static str, msg: impl Into<String>) {
    let s = Status { state, msg: msg.into() };
    shell.note(format!("service {state} {}", s.msg));
    *shell.service.status.lock().unwrap() = s.clone();
    let _ = app.emit("lemon://service", s);
}

fn quitting(shell: &ShellState) -> bool {
    *shell.phase.lock().unwrap() == Phase::Exiting
}

/// 后台启动并看护服务，不挡首屏。意外退出最多自动重启 3 次。
pub fn start(app: AppHandle, shell: ShellState) {
    {
        let mut m = shell.service.managed.lock().unwrap();
        if *m {
            return;
        }
        *m = true;
    }
    std::thread::spawn(move || {
        let mut tries = 0;
        loop {
            let began = Instant::now();
            let cfg = match load_config(&app) {
                Ok(Some(c)) => c,
                Ok(None) => {
                    set_status(&app, &shell, "unconfigured", "还没有设置草稿服务");
                    break;
                }
                Err(e) => {
                    set_status(&app, &shell, "failed", e);
                    break;
                }
            };
            let why = run_once(&app, &shell, &cfg);
            *shell.service.endpoint.lock().unwrap() = None;
            if quitting(&shell) {
                break;
            }
            // 稳定跑过一分钟的，重新给满重启次数
            tries = if began.elapsed() > Duration::from_secs(60) { 1 } else { tries + 1 };
            if tries > MAX_RESTARTS {
                set_status(&app, &shell, "failed", format!("草稿服务起不来：{why}"));
                break;
            }
            set_status(&app, &shell, "stopped", format!("{why}，正在重启（第 {tries} 次）"));
            std::thread::sleep(Duration::from_millis(400 * tries as u64));
        }
        *shell.service.managed.lock().unwrap() = false;
    });
}

/// 跑一次服务，直到它退出。返回给人看的原因。
fn run_once(app: &AppHandle, shell: &ShellState, cfg: &Config) -> String {
    let t = Instant::now();
    set_status(app, shell, "starting", "");
    let data = cfg.data_dir.clone().unwrap_or_default();
    if let Err(e) = std::fs::create_dir_all(&data) {
        return format!("建不了草稿目录：{e}");
    }
    let mut cmd = Command::new(&cfg.python);
    cmd.args(["-I", "-B"]);
    if cfg!(windows) {
        cmd.args(["-X", "utf8"]); // 中文 Windows 默认按 GBK 读写，流水线全是 UTF-8
    } else {
        cmd.current_dir("/");
    }
    cmd.arg(&cfg.script).arg("--data-dir").arg(&data);
    if let Some(r) = &cfg.registry {
        cmd.arg("--registry").arg(r);
    }
    // stdin 写端由外壳一直拿着：外壳崩溃或被强杀时管道自动关闭，服务读到 EOF 自己退出
    cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());

    // 登记和「是否正在退出」的判断放在同一把锁里：退出流程要先拿到这把锁才收子进程，不会漏掉刚起的服务
    let (pid, stdout, stderr) = {
        let mut kids = shell.children.lock().unwrap();
        if quitting(shell) {
            return "正在退出".into();
        }
        let mut child = match proc::spawn(&mut cmd) {
            Ok(c) => c,
            Err(e) => return format!("启动失败：{e}"),
        };
        let r = (child.id(), child.stdout.take().unwrap(), child.stderr.take().unwrap());
        kids.push(child);
        r
    };
    shell.note(format!("service spawned pid={pid}"));

    {
        let shell = shell.clone();
        std::thread::spawn(move || {
            let mut r = BufReader::new(stderr);
            while let Some(line) = read_line(&mut r) {
                shell.note(format!("service stderr: {}", redact(&line)));
            }
        });
    }

    // stdout 第一行是就绪信息（含凭证），之后的内容读掉不记，免得管道写满卡住服务
    let (tx, rx) = std::sync::mpsc::channel();
    let reader = std::thread::spawn(move || {
        let mut r = BufReader::new(stdout);
        let first = read_line(&mut r);
        let _ = tx.send(first.as_deref().and_then(parse_ready));
        while read_line(&mut r).is_some() {}
    });
    let why = match rx.recv_timeout(READY_WAIT) {
        Ok(Some(ep)) => {
            *shell.service.endpoint.lock().unwrap() = Some(ep);
            shell.note(format!("service ready in {}ms", t.elapsed().as_millis()));
            set_status(app, shell, "ready", "");
            let _ = reader.join(); // stdout 关闭 = 服务退出
            "草稿服务意外退出".to_string()
        }
        Ok(None) => "草稿服务没有给出正确的就绪信息".into(),
        Err(_) => "草稿服务 10 秒内没有就绪".into(),
    };
    if !quitting(shell) {
        retire(shell, pid);
    }
    why
}

/// 收掉一个已退出或没就绪的服务组并从登记表里移除。退出流程进行中不插手。
fn retire(shell: &ShellState, pid: u32) {
    let mut kids = shell.children.lock().unwrap();
    let Some(i) = kids.iter().position(|c| c.id() == pid) else { return };
    proc::ask_exit(&mut kids[i]);
    let deadline = Instant::now() + crate::TERM_GRACE;
    while Instant::now() < deadline {
        let _ = kids[i].try_wait();
        if !proc::alive(pid) {
            break;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    if proc::alive(pid) {
        proc::kill(pid);
    }
    let _ = kids.remove(i).wait();
    proc::forget(pid);
}

fn read_line(r: &mut impl BufRead) -> Option<String> {
    let mut buf = Vec::new();
    match r.by_ref().take(MAX_LINE).read_until(b'\n', &mut buf) {
        Ok(n) if n > 0 => Some(String::from_utf8_lossy(&buf).trim_end().to_string()),
        _ => None,
    }
}

fn parse_ready(line: &str) -> Option<Endpoint> {
    let v: Value = serde_json::from_str(line).ok()?;
    let port = u16::try_from(v["port"].as_u64()?).ok().filter(|p| *p > 0)?;
    let token = v["token"].as_str()?;
    let ok = v["v"] == 2 && v["event"] == "ready" && token.len() == 64 && token.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'));
    ok.then(|| Endpoint { port, token: token.into() })
}

/// 日志兜底：凡是 32 位以上连续十六进制一律抹掉，服务万一把凭证打到 stderr 也不会落进日志。
fn redact(line: &str) -> String {
    let mut out = String::new();
    let mut run = String::new();
    let flush = |run: &mut String, out: &mut String| {
        if run.len() >= 32 { out.push_str("[已隐藏]") } else { out.push_str(run) }
        run.clear();
    };
    for c in line.chars() {
        if c.is_ascii_hexdigit() {
            run.push(c);
        } else {
            flush(&mut run, &mut out);
            out.push(c);
        }
    }
    flush(&mut run, &mut out);
    out
}

fn encode_segment(s: &str) -> String {
    s.bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => (b as char).to_string(),
            _ => format!("%{b:02X}"),
        })
        .collect()
}

#[derive(Serialize)]
pub struct Reply {
    /// HTTP 状态码；0 表示没拿到完整回应，这时不知道服务有没有写成功，页面要先 GET 再判断。
    status: u16,
    body: Value,
}

fn no_reply(code: &str, msg: &str) -> Reply {
    Reply { status: 0, body: json!({ "ok": false, "code": code, "msg": msg }) }
}

/// 返回状态码和原始字节：草稿和列表是 JSON，单句原声是 WAV。
#[cfg(test)]
fn http(ep: &Endpoint, method: &str, path: &str, body: Option<&[u8]>) -> std::io::Result<(u16, Vec<u8>)> {
    http_full(ep, method, path, body, None, HTTP_WAIT).map(|r| (r.status, r.raw))
}

struct Raw {
    status: u16,
    content_range: Option<String>,
    raw: Vec<u8>,
}

fn http_full(ep: &Endpoint, method: &str, path: &str, body: Option<&[u8]>, range: Option<(u64, u64)>, wait: Duration) -> std::io::Result<Raw> {
    let bad = |m: &str| std::io::Error::new(std::io::ErrorKind::InvalidData, m.to_string());
    let mut s = TcpStream::connect_timeout(&SocketAddr::from((Ipv4Addr::LOCALHOST, ep.port)), Duration::from_secs(1))?;
    s.set_read_timeout(Some(wait))?;
    s.set_write_timeout(Some(HTTP_WAIT))?;
    let mut req = format!("{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nAuthorization: Bearer {}\r\nConnection: close\r\n", ep.port, ep.token);
    if let Some((from, to)) = range {
        req += &format!("Range: bytes={from}-{to}\r\n");
    }
    if let Some(b) = body {
        req += &format!("Content-Type: application/json; charset=utf-8\r\nContent-Length: {}\r\n", b.len());
    }
    req += "\r\n";
    let mut raw = req.into_bytes();
    raw.extend_from_slice(body.unwrap_or_default());
    s.write_all(&raw)?;
    let mut r = BufReader::new(s);
    let head = read_line(&mut r).ok_or_else(|| bad("empty response"))?;
    let status = head.split(' ').nth(1).and_then(|c| c.parse().ok()).ok_or_else(|| bad("bad status line"))?;
    let (mut len, mut content_range) = (None, None);
    loop {
        let l = read_line(&mut r).ok_or_else(|| bad("headers cut short"))?;
        if l.is_empty() {
            break;
        }
        if let Some((k, v)) = l.split_once(':') {
            if k.eq_ignore_ascii_case("content-length") {
                len = v.trim().parse::<usize>().ok();
            } else if k.eq_ignore_ascii_case("content-range") {
                content_range = Some(v.trim().to_string());
            }
        }
    }
    let len = len.filter(|n| *n <= 16 * 1024 * 1024).ok_or_else(|| bad("no content length"))?;
    let mut buf = vec![0; len];
    r.read_exact(&mut buf)?;
    Ok(Raw { status, content_range, raw: buf })
}

fn project_path(project: &str, tail: &str) -> String {
    format!("/api/v2/projects/{}/{tail}", encode_segment(project))
}

/// 发一次请求。Err 里是给页面的说明：没就绪、没回应。
async fn send(shell: ShellState, method: &'static str, path: String, body: Option<Vec<u8>>) -> Result<(u16, Vec<u8>), Reply> {
    send_wait(shell, method, path, body, HTTP_WAIT).await
}

async fn send_wait(shell: ShellState, method: &'static str, path: String, body: Option<Vec<u8>>, wait: Duration) -> Result<(u16, Vec<u8>), Reply> {
    let Some(ep) = shell.service.endpoint.lock().unwrap().clone() else {
        return Err(no_reply("SERVICE_DOWN", "草稿服务还没就绪"));
    };
    tauri::async_runtime::spawn_blocking(move || {
        http_full(&ep, method, &path, body.as_deref(), None, wait).map(|r| (r.status, r.raw)).map_err(|e| {
            // 只记错误种类，不记请求内容和工程名
            shell.note(format!("service {method} no reply: {:?}", e.kind()));
            no_reply("NO_REPLY", "草稿服务没有回应")
        })
    })
    .await
    .unwrap_or_else(|_| Err(no_reply("NO_REPLY", "草稿服务没有回应")))
}

fn as_json((status, raw): (u16, Vec<u8>)) -> Reply {
    match serde_json::from_slice(&raw) {
        Ok(body) => Reply { status, body },
        Err(_) => no_reply("NO_REPLY", "草稿服务的回应看不懂"),
    }
}

async fn call(shell: ShellState, method: &'static str, path: String, body: Option<Vec<u8>>) -> Reply {
    send(shell, method, path, body).await.map_or_else(|e| e, as_json)
}

#[tauri::command]
pub async fn words_get(shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(call(shell.inner().clone(), "GET", "/api/v2/words".into(), None).await)
}

#[tauri::command]
pub async fn words_save(words: String, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(post(shell.inner(), "/api/v2/words".into(), json!({"words": words}), HTTP_WAIT).await)
}

#[tauri::command]
pub async fn project_archive(project: String, confirm: bool, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(post(shell.inner(), project_path(&project, "archive"), json!({"confirm": confirm}), Duration::from_secs(130)).await)
}

#[tauri::command]
pub async fn project_restore(project: String, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(post(shell.inner(), project_path(&project, "restore"), json!({}), HTTP_WAIT).await)
}

#[tauri::command]
pub async fn model_get(shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(call(shell.inner().clone(), "GET", "/api/v2/model".into(), None).await)
}

#[tauri::command]
pub async fn model_test(config: Value, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(post(shell.inner(), "/api/v2/model/test".into(), config, Duration::from_secs(25)).await)
}

#[tauri::command]
pub async fn model_save(config: Value, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(post(shell.inner(), "/api/v2/model/save".into(), config, HTTP_WAIT).await)
}

#[tauri::command]
pub async fn draft_get(project: String, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(call(shell.inner().clone(), "GET", project_path(&project, "draft"), None).await)
}

#[tauri::command]
pub async fn draft_put(project: String, base_rev: u64, draft: Value, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    let body = serde_json::to_vec(&json!({ "baseRev": base_rev, "draft": draft })).map_err(|e| e.to_string())?;
    Ok(call(shell.inner().clone(), "PUT", project_path(&project, "draft"), Some(body)).await)
}

#[tauri::command]
pub async fn projects_get(shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    let mut r = call(shell.inner().clone(), "GET", "/api/v2/projects".into(), None).await;
    for p in r.body.get_mut("projects").and_then(|v| v.as_array_mut()).into_iter().flatten().filter_map(|p| p.as_object_mut()) {
        let to = p.get("id").and_then(|v| v.as_str()).and_then(|id| thumb_url(id, p.get("thumbUrl")?.as_str()?));
        p.insert("thumbUrl".into(), json!(to));
    }
    Ok(r)
}

/// 页面用的自定义地址。Windows 的网页引擎不认自定义协议，要写成 http://<名字>.localhost。
fn page_url(scheme: &str, rest: &str) -> String {
    if cfg!(windows) { format!("http://{scheme}.localhost/{rest}") } else { format!("{scheme}://localhost/{rest}") }
}

/// 服务给的缩略图地址要带凭证才能取，换成外壳自己的 lemon-thumb://。只留版本号，画面换了页面才会重新取。
fn thumb_url(id: &str, from: &str) -> Option<String> {
    let v = from.split_once("?v=").map_or("0", |x| x.1);
    let fine = !v.is_empty() && v.len() <= 64 && v.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b));
    fine.then(|| page_url("lemon-thumb", &format!("{}?v={v}", encode_segment(id))))
}

#[tauri::command]
pub async fn segments_get(project: String, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(call(shell.inner().clone(), "GET", project_path(&project, "segments"), None).await)
}

/// 单句原声：成功给页面原始 WAV 字节；失败给和其他接口一样的说明。地址由外壳自己拼，不用页面传来的路径。
#[tauri::command]
pub async fn segment_audio(project: String, segment: String, shell: tauri::State<'_, ShellState>) -> Result<tauri::ipc::Response, Reply> {
    let path = project_path(&project, &format!("segments/{}/audio", encode_segment(&segment)));
    match send(shell.inner().clone(), "GET", path, None).await? {
        (200, wav) if wav.starts_with(b"RIFF") => Ok(tauri::ipc::Response::new(wav)),
        (200, _) => Err(no_reply("AUDIO_READ_FAILED", "原声格式不对")),
        other => Err(as_json(other)),
    }
}

// ---- 全流程：新建、进度、成片、说一句、导出。见《柠剪v2-全流程服务接口-v1》 ----

async fn post(shell: &ShellState, path: String, body: Value, wait: Duration) -> Reply {
    send_wait(shell.clone(), "POST", path, Some(body.to_string().into_bytes()), wait).await.map_or_else(|e| e, as_json)
}

#[tauri::command]
pub async fn templates_get(shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(call(shell.inner().clone(), "GET", "/api/v2/templates".into(), None).await)
}

#[tauri::command]
pub async fn project_create(video_path: String, template: String, script: String, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    let body = json!({ "videoPath": video_path, "template": template, "script": script, "autoStart": true });
    Ok(post(shell.inner(), "/api/v2/projects".into(), body, COPY_WAIT).await)
}

#[tauri::command]
pub async fn job_get(project: String, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(call(shell.inner().clone(), "GET", project_path(&project, "status"), None).await)
}

#[tauri::command]
pub async fn job_start(project: String, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(post(shell.inner(), project_path(&project, "start"), json!({}), HTTP_WAIT).await)
}

#[tauri::command]
pub async fn job_resume(project: String, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(post(shell.inner(), project_path(&project, "resume"), json!({}), HTTP_WAIT).await)
}

/// 成片信息。视频地址换成外壳自己的 lemon-video://，页面不用知道端口和凭证。
#[tauri::command]
pub async fn preview_get(project: String, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    let mut r = call(shell.inner().clone(), "GET", project_path(&project, "preview"), None).await;
    if let Some(b) = r.body.as_object_mut() {
        b.remove("voiceOnlyUrl");
        if b.get("videoUrl").is_some_and(Value::is_string) {
            b.insert("videoUrl".into(), json!(page_url("lemon-video", &encode_segment(&project))));
        }
    }
    Ok(r)
}

#[tauri::command]
pub async fn edit_command(project: String, instruction: String, target: Option<Value>, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    let mut body = json!({ "instruction": instruction });
    if let Some(t) = target {
        body["target"] = t;
    }
    Ok(post(shell.inner(), project_path(&project, "edit-command"), body, HTTP_WAIT * 24).await)
}

#[tauri::command]
pub async fn edit_undo(project: String, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(post(shell.inner(), project_path(&project, "undo"), json!({}), HTTP_WAIT).await)
}

#[tauri::command]
pub async fn draft_apply(project: String, rev: u64, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    Ok(post(shell.inner(), project_path(&project, "apply-draft"), json!({ "rev": rev }), HTTP_WAIT).await)
}

/// 给人看的位置，跟访达里的叫法一样：「影片 › 柠剪」。不给页面完整路径。
fn friendly_folder(file: &std::path::Path, home: Option<&std::path::Path>) -> String {
    let dir = file.parent().unwrap_or(file);
    if let Some(rel) = home.and_then(|h| dir.strip_prefix(h).ok()) {
        let names: Vec<String> = rel.iter().enumerate().map(|(i, n)| {
            let n = n.to_string_lossy();
            match (i, n.as_ref()) {
                (0, "Movies") => "影片".into(),
                (0, "Videos") => "视频".into(),
                (0, "Downloads") => "下载".into(),
                (0, "Desktop") => "桌面".into(),
                (0, "Documents") => if cfg!(windows) { "文档" } else { "文稿" }.into(),
                _ => n.into_owned(),
            }
        }).collect();
        if !names.is_empty() && names[0] != "Library" && names[0] != "AppData" {
            return names.join(" › ");
        }
    }
    dir.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default()
}

#[tauri::command]
pub async fn video_export(project: String, app: AppHandle, shell: tauri::State<'_, ShellState>) -> Result<Reply, String> {
    let mut r = post(shell.inner(), project_path(&project, "export"), json!({ "track": "full" }), COPY_WAIT).await;
    if let Some(b) = r.body.as_object_mut() {
        if let Some(p) = b.remove("filePath").and_then(|v| v.as_str().map(PathBuf::from)) {
            b.insert("folder".into(), json!(friendly_folder(&p, app.path().home_dir().ok().as_deref())));
            *shell.service.exported.lock().unwrap() = Some(p);
        }
    }
    Ok(r)
}

/// 在访达里选中刚导出的文件。只认外壳记下的那一个。
#[tauri::command]
pub fn reveal_export(shell: tauri::State<ShellState>) -> Result<(), String> {
    let p = shell.service.exported.lock().unwrap().clone().filter(|p| p.is_file()).ok_or("文件不在原来的位置了，可以再导出一次")?;
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // explorer 自己解析参数，引号只能包住路径；它成功时也返回 1，只看有没有起来
        let st = Command::new("explorer").raw_arg(format!("/select,\"{}\"", p.display())).spawn();
        st.map(|_| ()).map_err(|_| "打不开文件夹，请再点一次".into())
    }
    #[cfg(not(windows))]
    {
        let st = Command::new("/usr/bin/open").arg("-R").arg(&p).status();
        if st.is_ok_and(|s| s.success()) { Ok(()) } else { Err("打不开访达，请再点一次".into()) }
    }
}

/// 浏览器要的范围 → 向服务要的范围（起点、终点都含），一次不超过 VIDEO_CHUNK。看不懂的范围返回 None。
fn clamp_range(h: Option<&str>) -> Option<(u64, u64)> {
    let Some(h) = h else { return Some((0, VIDEO_CHUNK - 1)) };
    let (a, b) = h.trim().strip_prefix("bytes=")?.split_once('-')?;
    let from: u64 = a.parse().ok()?;
    let most = from.checked_add(VIDEO_CHUNK - 1)?;
    let to = if b.is_empty() { most } else { b.parse::<u64>().ok()?.min(most) };
    (to >= from).then_some((from, to))
}

/// 地址里只能有一段编码好的工程名，多一个斜杠都不收
fn one_segment(path: &str) -> Option<String> {
    let id = path.trim_start_matches('/');
    let fine = !id.is_empty() && id != "." && id != ".." && id.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_.~%".contains(&b));
    fine.then(|| id.to_string())
}

// WebKit 在主线程取消请求。所有回传（包括错误）也在主线程完成，
// 避免取消插入任务校验和 didFinish 之间。网络和响应构造仍在后台。
fn media_response(
    app: AppHandle,
    done: tauri::UriSchemeResponder,
    fetch: impl FnOnce() -> tauri::http::Response<Vec<u8>> + Send + 'static,
) {
    std::thread::spawn(move || {
        let response = fetch();
        // 退出时事件循环可能已关闭，不能退回后台线程调用 WebKit。
        if app.run_on_main_thread(move || done.respond(response)).is_err() {
            eprintln!("[lemon] media response skipped: main thread unavailable");
        }
    });
}

/// lemon-thumb://localhost/<工程>?v=…：工程列表里的小图。没有就回错误码，页面放占位图标。
pub fn thumb(app: AppHandle, shell: ShellState, req: tauri::http::Request<Vec<u8>>, done: tauri::UriSchemeResponder) {
    media_response(app, done, move || {
        let plain = |st: u16| tauri::http::Response::builder().status(st).body(Vec::new()).unwrap();
        let Some(id) = one_segment(req.uri().path()) else { return plain(400) };
        let Some(ep) = shell.service.endpoint.lock().unwrap().clone() else { return plain(503) };
        match http_full(&ep, "GET", &format!("/api/v2/projects/{id}/thumb"), None, None, HTTP_WAIT) {
            Ok(Raw { status: 200, raw, .. }) if raw.starts_with(&[0xff, 0xd8]) => {
                let r = tauri::http::Response::builder().status(200).header("Content-Type", "image/jpeg").header("Cache-Control", "private, max-age=86400").body(raw);
                r.unwrap_or_else(|_| plain(502))
            }
            Ok(r) => plain(if r.status < 400 { 502 } else { r.status }),
            Err(_) => plain(502),
        }
    });
}

/// lemon-video://localhost/<工程>：把成片一段一段转给播放器。
pub fn video(app: AppHandle, shell: ShellState, req: tauri::http::Request<Vec<u8>>, done: tauri::UriSchemeResponder) {
    media_response(app, done, move || {
        let plain = |st: u16| tauri::http::Response::builder().status(st).body(Vec::new()).unwrap();
        let Some(id) = one_segment(req.uri().path()) else { return plain(400) };
        let Some(range) = clamp_range(req.headers().get("range").and_then(|v| v.to_str().ok())) else { return plain(416) };
        let Some(ep) = shell.service.endpoint.lock().unwrap().clone() else { return plain(503) };
        match http_full(&ep, "GET", &format!("/api/v2/projects/{id}/preview/video"), None, Some(range), HTTP_WAIT) {
            Ok(Raw { status: 206, content_range: Some(cr), raw }) => {
                let r = tauri::http::Response::builder().status(206).header("Content-Type", "video/mp4").header("Accept-Ranges", "bytes")
                    .header("Cache-Control", "no-store").header("Content-Range", cr).header("Content-Length", raw.len()).body(raw);
                r.unwrap_or_else(|_| plain(502))
            }
            Ok(r) => plain(if r.status == 206 || r.status < 400 { 502 } else { r.status }),
            Err(e) => {
                shell.note(format!("video no reply: {:?}", e.kind()));
                plain(502)
            }
        }
    });
}

#[tauri::command]
pub fn service_status(shell: tauri::State<ShellState>) -> Status {
    shell.service.status.lock().unwrap().clone()
}

/// 页面点「重试」：服务已停掉时重新拉起；正在跑则什么也不做。
#[tauri::command]
pub fn service_retry(app: AppHandle, shell: tauri::State<ShellState>) {
    start(app, shell.inner().clone());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ready_line_is_strict() {
        let tok = "a1".repeat(32);
        let line = |v: u8, ev: &str, port: u32, t: &str| json!({"v": v, "event": ev, "port": port, "token": t}).to_string();
        assert_eq!(parse_ready(&line(2, "ready", 49152, &tok)).unwrap().port, 49152);
        assert!(parse_ready(&line(1, "ready", 49152, &tok)).is_none());
        assert!(parse_ready(&line(2, "hello", 49152, &tok)).is_none());
        assert!(parse_ready(&line(2, "ready", 0, &tok)).is_none());
        assert!(parse_ready(&line(2, "ready", 70000, &tok)).is_none());
        assert!(parse_ready(&line(2, "ready", 49152, "short")).is_none());
        assert!(parse_ready(&line(2, "ready", 49152, &format!("{}\r\nX: y", &tok[..58]))).is_none());
        assert!(parse_ready("not json").is_none());
    }

    #[test]
    fn token_never_survives_redaction() {
        let tok = "0f".repeat(32);
        let out = redact(&format!("boom token={tok} port=49152"));
        assert!(!out.contains(&tok) && out.contains("port=49152") && out.contains("[已隐藏]"));
    }

    #[test]
    fn project_id_stays_one_segment() {
        assert_eq!(encode_segment("../a b/灯?"), "..%2Fa%20b%2F%E7%81%AF%3F");
        assert_eq!(project_path("projects/示例", "segments"), "/api/v2/projects/projects%2F%E7%A4%BA%E4%BE%8B/segments");
    }

    #[test]
    fn thumb_address_is_ours() {
        assert_eq!(thumb_url("projects/示例", "/api/v2/projects/x/thumb?v=a1-9").unwrap(), page_url("lemon-thumb", "projects%2F%E7%A4%BA%E4%BE%8B?v=a1-9"));
        assert_eq!(thumb_url("p", "/api/v2/projects/p/thumb").unwrap(), page_url("lemon-thumb", "p?v=0"));
        assert!(thumb_url("p", "/x?v=a&b=<").is_none());
        assert_eq!(one_segment("/p-1%2Fa").as_deref(), Some("p-1%2Fa"));
        for bad in ["/", "/a/b", "/..", "/a?b"] { assert!(one_segment(bad).is_none(), "{bad}"); }
    }

    #[test]
    fn video_range_is_clamped() {
        let m = VIDEO_CHUNK;
        assert_eq!(clamp_range(None), Some((0, m - 1)));
        assert_eq!(clamp_range(Some("bytes=0-1")), Some((0, 1)));
        assert_eq!(clamp_range(Some("bytes=100-")), Some((100, 100 + m - 1)));
        assert_eq!(clamp_range(Some("bytes=5-99999999999")), Some((5, 5 + m - 1)));
        for bad in ["bytes=9-3", "bytes=-5", "items=0-1", "bytes=a-b", "bytes=18446744073709551615-"] {
            assert_eq!(clamp_range(Some(bad)), None, "{bad}");
        }
    }

    #[test]
    fn page_url_fits_the_system() {
        assert_eq!(page_url("lemon-video", "p"), if cfg!(windows) { "http://lemon-video.localhost/p" } else { "lemon-video://localhost/p" });
    }

    #[test]
    fn folder_reads_like_finder() {
        let home = std::path::Path::new("/home/example");
        let f = |p: &str| friendly_folder(std::path::Path::new(p), Some(home));
        assert_eq!(f("/home/example/Movies/柠剪/a.mp4"), "影片 › 柠剪");
        assert_eq!(f("/home/example/Downloads/a.mp4"), "下载");
        assert_eq!(f("/home/example/Library/App/exports/a.mp4"), "exports");
        assert_eq!(f("/Volumes/盘/成片/a.mp4"), "成片");
    }

    /// 二进制原样送达：音频里有换行和 0 字节也不能变
    #[test]
    fn body_bytes_survive() {
        let l = std::net::TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = l.local_addr().unwrap().port();
        let t = std::thread::spawn(move || {
            let (mut s, _) = l.accept().unwrap();
            let mut req = String::new();
            let mut r = BufReader::new(s.try_clone().unwrap());
            while !req.ends_with("\r\n\r\n") { r.read_line(&mut req).unwrap(); }
            s.write_all(b"HTTP/1.0 200 OK\r\nContent-Type: audio/wav\r\nContent-Length: 8\r\n\r\nRIFF\r\n\0\xff").unwrap();
            req
        });
        let (st, raw) = http(&Endpoint { port, token: "t".into() }, "GET", "/x", None).unwrap();
        assert_eq!((st, raw.as_slice()), (200, &b"RIFF\r\n\0\xff"[..]));
        assert!(t.join().unwrap().contains("Authorization: Bearer t\r\n"));
    }
}
