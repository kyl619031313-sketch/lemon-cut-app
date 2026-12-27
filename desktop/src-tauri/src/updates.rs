// Only this module holds the verified package. No URLs, signatures or bytes from the WebView.
use crate::{service, Phase, ShellState};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_updater::{Error, Update, UpdaterExt};
use time::{format_description::well_known::Rfc3339, OffsetDateTime};

#[derive(Clone, Serialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct View {
    v: u8,
    phase: &'static str,
    current_version: String,
    new_version: Option<String>,
    notes: Option<String>,
    received_bytes: u64,
    total_bytes: Option<u64>,
    checked_at: Option<String>,
    error: Value,
}
#[derive(Default)]
struct Session {
    view: View,
    release: Option<Update>,
    bytes: Option<Arc<Vec<u8>>>,
}
#[derive(Default)]
pub struct Store(Mutex<Session>);

fn change(app: &AppHandle, f: impl FnOnce(&mut Session) -> bool) -> View {
    let store = app.state::<Store>();
    let mut s = store.0.lock().unwrap();
    if s.view.v == 0 {
        s.view.v = 1;
        s.view.phase = "idle";
        s.view.current_version = app.package_info().version.to_string();
    }
    if f(&mut s) {
        let _ = app.emit("lemon://update", &s.view);
    }
    s.view.clone()
}
fn classify(e: Error) -> &'static str {
    match e {
        Error::EmptyEndpoints => "NOT_CONFIGURED",
        Error::Base64(_)
        | Error::SignatureUtf8(_)
        | Error::Minisign(_)
        | Error::SignedVersionMismatch { .. }
        | Error::MissingSignedVersion => "BAD_SIGNATURE",
        Error::Io(e) if e.raw_os_error() == Some(libc::ENOSPC) => "DISK_FULL",
        Error::Io(e)
            if e.kind() == std::io::ErrorKind::PermissionDenied
                || e.raw_os_error() == Some(libc::EROFS) =>
        {
            "NO_PERMISSION"
        }
        Error::AuthenticationFailed | Error::TempDirNotOnSameMountPoint => "NO_PERMISSION",
        Error::Network(_) => "OFFLINE",
        Error::Reqwest(e) if e.is_connect() || e.is_timeout() => "OFFLINE",
        Error::Reqwest(_)
        | Error::ReleaseNotFound
        | Error::TargetsNotFound(_)
        | Error::Serialization(_) => "SERVER",
        _ => "UNKNOWN",
    }
}
fn fail(app: &AppHandle, step: &str, code: &str) -> View {
    let msg = match code {
        "NOT_CONFIGURED" => "这个版本还没有配置更新来源。",
        "OLD_SERVICE" => "剪辑服务需要先升级，暂时无法自动安装。",
        "BUSY" => "请等剪片和保存完成，再点重启安装。",
        "UNSAVED" => "无法确认剪辑服务空闲，已暂停安装。",
        "NO_PERMISSION" => "请将软件移到有写入权限的应用程序文件夹后重试。",
        "BAD_SIGNATURE" => "更新包签名或版本不匹配，已拒绝安装。",
        "DISK_FULL" => "磁盘空间不足，请腾出空间后重试。",
        "OFFLINE" => "连不上更新服务，请检查网络后重试。",
        "SERVER" => "更新服务没有返回可用的版本信息或文件。",
        _ => "更新没有完成，请稍后重试。",
    };
    let code = if code == "OLD_SERVICE" {
        "NOT_CONFIGURED"
    } else {
        code
    };
    change(app, |s| {
        s.view.phase =
            if step == "install" && matches!(code, "BUSY" | "UNSAVED") && s.bytes.is_some() {
                "ready"
            } else {
                "failed"
            };
        s.view.error = json!({"step":step,"code":code,"msg":msg});
        if s.view.phase == "failed" {
            s.bytes = None;
        }
        if code == "BAD_SIGNATURE" {
            s.release = None;
        }
        true
    })
}
#[tauri::command]
pub fn update_state(app: AppHandle) -> View {
    change(&app, |_| false)
}

#[tauri::command]
pub async fn update_check(app: AppHandle) -> View {
    let mut start = false;
    let view = change(&app, |s| {
        if !matches!(s.view.phase, "idle" | "latest" | "available" | "failed") {
            return false;
        }
        start = true;
        s.release = None;
        s.view = View {
            phase: "checking",
            v: 1,
            current_version: s.view.current_version.clone(),
            checked_at: s.view.checked_at.clone(),
            ..Default::default()
        };
        true
    });
    if !start {
        return view;
    }
    let updater = match app
        .updater_builder()
        .timeout(Duration::from_secs(120))
        .build()
    {
        Ok(u) => u,
        Err(e) => return fail(&app, "check", classify(e)),
    };
    match updater.check().await {
        Err(e) => fail(&app, "check", classify(e)),
        Ok(r) => change(&app, |s| {
            s.view.phase = if r.is_some() { "available" } else { "latest" };
            s.view.checked_at = OffsetDateTime::now_utc().format(&Rfc3339).ok();
            s.view.new_version = r.as_ref().map(|u| u.version.clone());
            s.view.notes = r.as_ref().and_then(|u| u.body.clone());
            s.release = r;
            true
        }),
    }
}
#[tauri::command]
pub async fn update_download(app: AppHandle) -> View {
    let mut release = None;
    let view = change(&app, |s| {
        if !matches!(s.view.phase, "available" | "failed") || s.release.is_none() {
            return false;
        }
        release = s.release.clone();
        s.view.phase = "downloading";
        s.view.received_bytes = 0;
        s.view.total_bytes = None;
        s.view.error = Value::Null;
        true
    });
    let Some(u) = release else {
        if view.phase == "failed" {
            return update_check(app).await;
        }
        return view;
    };
    tauri::async_runtime::spawn(async move {
        let mut tick = Instant::now();
        let result = u
            .download(
                |size, total| {
                    change(&app, |s| {
                        s.view.received_bytes += size as u64;
                        s.view.total_bytes = total;
                        if tick.elapsed() < Duration::from_millis(100) {
                            return false;
                        }
                        tick = Instant::now();
                        true
                    });
                },
                || {},
            )
            .await;
        match result {
            Ok(bytes) => change(&app, |s| {
                s.bytes = Some(Arc::new(bytes));
                s.view.phase = "ready";
                true
            }),
            Err(e) => fail(&app, "download", classify(e)),
        };
    });
    view
}
#[tauri::command]
pub async fn update_install(app: AppHandle) -> View {
    let shell = app.state::<ShellState>().inner().clone();
    let mut package = None;
    let view = change(&app, |s| {
        if s.view.phase != "ready" {
            return false;
        }
        package = s.release.clone().zip(s.bytes.clone());
        s.view.phase = "installing";
        s.view.error = Value::Null;
        true
    });
    let Some((update, bytes)) = package else {
        return view;
    };
    {
        let mut p = shell.phase.lock().unwrap();
        if *p != Phase::Running {
            return fail(&app, "install", "BUSY");
        }
        *p = Phase::Updating;
    }
    // Finder 首次运行隔离下载时会挂到只读 AppTranslocation，重试下载没有用。
    if std::env::current_exe().is_ok_and(|p| p.iter().any(|part| part == "AppTranslocation")) {
        *shell.phase.lock().unwrap() = Phase::Running;
        return fail(&app, "install", "NO_PERMISSION");
    }
    let result = match service::update_gate(shell.clone(), true).await {
        Err(code) => Err(code),
        Ok(()) => tauri::async_runtime::spawn_blocking(move || {
            update.install(bytes.as_slice()).map_err(classify)
        })
        .await
        .unwrap_or(Err("UNKNOWN")),
    };
    if let Err(code) = result {
        let mut why = code;
        if !matches!(code, "BUSY" | "OLD_SERVICE")
            && service::update_gate(shell.clone(), false).await.is_err()
        {
            why = "UNSAVED"
        }
        *shell.phase.lock().unwrap() = Phase::Running;
        return fail(&app, "install", why);
    }
    *shell.phase.lock().unwrap() = Phase::Exiting;
    shell.note("verified update installed; restarting");
    crate::kill_children(&shell);
    app.restart()
}
