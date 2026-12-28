//! Windows 的毛玻璃：整个窗口一块系统亚克力，页面在上面铺半透明面板。
//! 系统只给整窗材质，做不到 Mac 那样每块面板一块、缝隙直接露出桌面。
//! 只用微软写进文档的接口：窗口属性「系统背景材质」从 Windows 11 22H2（22621）起才有，更早的系统一律实色。
use std::ffi::c_void;
use windows_sys::w;
use windows_sys::Wdk::System::SystemServices::RtlGetVersion;
use windows_sys::Win32::Graphics::Dwm::{DwmGetWindowAttribute, DwmSetWindowAttribute, DWMSBT_TRANSIENTWINDOW, DWMWA_SYSTEMBACKDROP_TYPE, DWMWA_USE_IMMERSIVE_DARK_MODE};
use windows_sys::Win32::System::Registry::{RegGetValueW, HKEY_CURRENT_USER, RRF_RT_REG_DWORD};
use windows_sys::Win32::System::SystemInformation::OSVERSIONINFOW;

const MIN_BUILD: u32 = 22621;

/// 这台电脑的系统够不够新。版本问内核，不受兼容模式影响。
pub fn supported() -> bool {
    let mut v = OSVERSIONINFOW { dwOSVersionInfoSize: size_of::<OSVERSIONINFOW>() as u32, ..Default::default() };
    unsafe { RtlGetVersion(&mut v) == 0 && v.dwMajorVersion == 10 && v.dwBuildNumber >= MIN_BUILD }
}

/// 亚克力真的设上了没有。没设上页面就用实底。
pub fn ready(hwnd: *mut c_void) -> bool {
    let mut kind = 0i32;
    supported() && unsafe { DwmGetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE as u32, (&raw mut kind).cast(), 4) == 0 } && kind == DWMSBT_TRANSIENTWINDOW
}

/// 系统设置「个性化 → 颜色 → 透明效果」关着没有。读不到当没关，那时系统自己也会把材质换成实色。
pub fn transparency_off() -> bool {
    let (mut on, mut len) = (1u32, 4u32);
    let got = unsafe {
        RegGetValueW(HKEY_CURRENT_USER, w!("Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize"), w!("EnableTransparency"),
            RRF_RT_REG_DWORD, std::ptr::null_mut(), (&raw mut on).cast(), &mut len)
    };
    got == 0 && on == 0
}

/// 材质和标题栏跟着页面的深浅色走，不然深色页面后面垫着浅色玻璃。
pub fn set_dark(hwnd: *mut c_void, dark: bool) {
    let on = dark as i32;
    unsafe { DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE as u32, (&raw const on).cast(), 4) };
}
