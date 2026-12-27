//! 子进程连同它再起的进程（FFmpeg 等）一起收。Mac 用进程组和信号；Windows 没有这两样，用「作业对象」代替。
use std::io;
use std::process::{Child, Command};

/// 起一个自成一组的子进程。
pub fn spawn(cmd: &mut Command) -> io::Result<Child> {
    imp::spawn(cmd)
}
/// 组里还有没有活着的成员（组长已退、孙进程如 FFmpeg 还在，也算活着）。
pub fn alive(pid: u32) -> bool {
    imp::alive(pid)
}
/// 请整组自己收尾退出。
pub fn ask_exit(child: &mut Child) {
    imp::ask_exit(child)
}
/// 整组强制结束。
pub fn kill(pid: u32) {
    imp::kill(pid)
}
/// 组已经收完，放掉登记。
pub fn forget(pid: u32) {
    imp::forget(pid)
}

#[cfg(unix)]
mod imp {
    use super::*;
    use std::os::unix::process::CommandExt;

    pub fn spawn(cmd: &mut Command) -> io::Result<Child> {
        cmd.process_group(0).spawn()
    }
    pub fn alive(pid: u32) -> bool {
        unsafe { libc::kill(-(pid as i32), 0) == 0 }
    }
    pub fn ask_exit(child: &mut Child) {
        unsafe { libc::kill(-(child.id() as i32), libc::SIGTERM) };
    }
    pub fn kill(pid: u32) {
        unsafe { libc::kill(-(pid as i32), libc::SIGKILL) };
    }
    pub fn forget(_: u32) {}
}

#[cfg(windows)]
mod imp {
    use super::*;
    use std::collections::HashMap;
    use std::os::windows::{io::AsRawHandle, process::CommandExt};
    use std::sync::{LazyLock, Mutex};
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::*;

    /// 不弹黑色命令行窗口；子进程再起的进程也跟着不弹。
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    /// 句柄随外壳进程一起关闭；关闭时系统会结束作业里剩下的全部进程，所以外壳被强杀也不留孤儿。
    struct Job(HANDLE);
    unsafe impl Send for Job {}
    impl Drop for Job {
        fn drop(&mut self) {
            unsafe { CloseHandle(self.0) };
        }
    }
    static JOBS: LazyLock<Mutex<HashMap<u32, Job>>> = LazyLock::new(Default::default);

    fn new_job() -> io::Result<Job> {
        unsafe {
            let h = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if h.is_null() {
                return Err(io::Error::last_os_error());
            }
            let job = Job(h);
            let mut lim: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            lim.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let size = std::mem::size_of_val(&lim) as u32;
            if SetInformationJobObject(h, JobObjectExtendedLimitInformation, (&lim as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(), size) == 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(job)
        }
    }

    pub fn spawn(cmd: &mut Command) -> io::Result<Child> {
        let job = new_job()?;
        let mut child = cmd.creation_flags(CREATE_NO_WINDOW).spawn()?;
        if unsafe { AssignProcessToJobObject(job.0, child.as_raw_handle()) } == 0 {
            let e = io::Error::last_os_error();
            let _ = child.kill();
            let _ = child.wait();
            return Err(e);
        }
        JOBS.lock().unwrap().insert(child.id(), job);
        Ok(child)
    }
    pub fn alive(pid: u32) -> bool {
        let jobs = JOBS.lock().unwrap();
        let Some(job) = jobs.get(&pid) else { return false };
        unsafe {
            let mut info: JOBOBJECT_BASIC_ACCOUNTING_INFORMATION = std::mem::zeroed();
            let size = std::mem::size_of_val(&info) as u32;
            let ok = QueryInformationJobObject(job.0, JobObjectBasicAccountingInformation, (&mut info as *mut JOBOBJECT_BASIC_ACCOUNTING_INFORMATION).cast(), size, std::ptr::null_mut());
            ok != 0 && info.ActiveProcesses > 0
        }
    }
    /// 没有 SIGTERM：关掉它的 stdin，服务读到结尾就会自己收尾退出。
    pub fn ask_exit(child: &mut Child) {
        drop(child.stdin.take());
    }
    pub fn kill(pid: u32) {
        if let Some(job) = JOBS.lock().unwrap().get(&pid) {
            unsafe { TerminateJobObject(job.0, 1) };
        }
    }
    pub fn forget(pid: u32) {
        JOBS.lock().unwrap().remove(&pid);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::Stdio;
    use std::time::{Duration, Instant};

    /// 组长先退、孙进程还在：仍算活着，强制结束后一个不剩。
    #[test]
    fn grandchild_is_collected() {
        let mut cmd = if cfg!(windows) { Command::new("cmd") } else { Command::new("/bin/sh") };
        if cfg!(windows) {
            cmd.args(["/c", "start /b ping -n 60 127.0.0.1 >nul"]);
        } else {
            cmd.args(["-c", "(trap '' TERM; while :; do sleep 1; done) & exit 0"]);
        }
        let mut c = spawn(cmd.stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::null())).unwrap();
        let pid = c.id();
        c.wait().unwrap();
        ask_exit(&mut c);
        std::thread::sleep(Duration::from_millis(200));
        assert!(alive(pid));
        kill(pid);
        let t = Instant::now();
        while alive(pid) && t.elapsed() < Duration::from_secs(3) {
            std::thread::sleep(Duration::from_millis(20));
        }
        assert!(!alive(pid));
        forget(pid);
    }
}
