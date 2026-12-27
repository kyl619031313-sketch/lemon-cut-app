//! 毛玻璃到底贴上没有。页面的压色很薄（浅 .30 / 深 .50），材质没贴上时后面直接是桌面，字会看不清，
//! 所以页面要先问这里；答「没有」就改用实底。
use objc2::{msg_send, runtime::AnyObject};

/// HUD 面板。tauri.conf.json 的 hudWindow、骨架窗和这里是同一个值。
pub const MATERIAL: isize = 13;

/// 窗口里有没有一块正常的 HUD 毛玻璃。必须在主线程调用；`win` 是 NSWindow 或空。
pub unsafe fn ready(win: *mut AnyObject) -> bool {
    if win.is_null() { return false }
    let view: *mut AnyObject = msg_send![win, contentView];
    if view.is_null() { return false }
    let frame: *mut AnyObject = msg_send![view, superview];
    let root = if frame.is_null() { view } else { frame };
    let fx: *mut AnyObject = msg_send![root, viewWithTag: 91376254isize]; // window-vibrancy 给毛玻璃视图定的编号
    if fx.is_null() { return false }
    let (material, blending, hidden): (isize, isize, bool) = (msg_send![fx, material], msg_send![fx, blendingMode], msg_send![fx, isHiddenOrHasHiddenAncestor]);
    material == MATERIAL && blending == 0 && !hidden
}
