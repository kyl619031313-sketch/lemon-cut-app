//! 材质检查的原生自查：建一个从不显示的 NSWindow，用外壳同一个库贴毛玻璃，看 glass::ready 判得对不对。
//! 不调用任何「显示窗口」的方法。运行：cargo test --test glass_native
#[path = "../src/glass.rs"]
mod glass;
use objc2::{encode::{Encode, Encoding}, msg_send, runtime::{AnyClass, AnyObject}};
use raw_window_handle::{AppKitWindowHandle, HandleError, HasWindowHandle, RawWindowHandle, WindowHandle};
use window_vibrancy::{apply_vibrancy, clear_vibrancy, NSVisualEffectMaterial as M, NSVisualEffectState as St};

#[repr(C)] #[derive(Clone, Copy)] struct Rect([f64; 4]);
const PT: Encoding = Encoding::Struct("CGPoint", &[f64::ENCODING, f64::ENCODING]);
const SZ: Encoding = Encoding::Struct("CGSize", &[f64::ENCODING, f64::ENCODING]);
unsafe impl Encode for Rect { const ENCODING: Encoding = Encoding::Struct("CGRect", &[PT, SZ]); }
struct Win(*mut AnyObject);
impl HasWindowHandle for Win {
    fn window_handle(&self) -> Result<WindowHandle<'_>, HandleError> {
        unsafe {
            let v: *mut AnyObject = msg_send![self.0, contentView];
            Ok(WindowHandle::borrow_raw(RawWindowHandle::AppKit(AppKitWindowHandle::new(std::ptr::NonNull::new(v.cast()).unwrap()))))
        }
    }
}
fn main() {
    unsafe {
        let _: *mut AnyObject = msg_send![AnyClass::get(c"NSApplication").unwrap(), sharedApplication];
        let w: *mut AnyObject = msg_send![AnyClass::get(c"NSWindow").unwrap(), alloc];
        let w: *mut AnyObject = msg_send![w, initWithContentRect: Rect([0., 0., 400., 300.]), styleMask: 0usize, backing: 2usize, defer: true];
        let win = Win(w);
        assert!(!glass::ready(std::ptr::null_mut()), "空窗口");
        assert!(!glass::ready(w), "还没贴");
        apply_vibrancy(&win, M::HudWindow, Some(St::Active), None).unwrap(); assert!(glass::ready(w), "贴好了却没认出来");
        clear_vibrancy(&win).unwrap(); assert!(!glass::ready(w), "撤掉后");
        apply_vibrancy(&win, M::UnderWindowBackground, Some(St::Active), None).unwrap(); assert!(!glass::ready(w), "材质不对");
        let shown: bool = msg_send![w, isVisible]; assert!(!shown, "窗口不该显示");
    }
    println!("材质检查 5/5 通过，没有显示窗口");
}
