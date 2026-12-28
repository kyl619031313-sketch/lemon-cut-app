//! 毛玻璃到底贴上没有。页面的压色很薄，材质没贴上时后面直接是桌面，字会看不清，
//! 所以页面要先问这里；答「没有」就改用实底。
//! 首页另有一套：整窗那块先藏起来，每块面板后面各垫一块，缝隙直接是桌面（见 panels）。
use objc2::encode::{Encode, Encoding};
use objc2::runtime::{AnyClass, AnyObject};
use objc2::msg_send;
use std::sync::Mutex;

/// HUD 面板。tauri.conf.json 的 hudWindow、骨架窗和这里是同一个值。
pub const MATERIAL: isize = 13;
/// 首页分块用的材质（全屏界面）：糊得够狠的几种里透色最多。
const PANEL_MATERIAL: isize = 15;
/// 和 app.css 里 .pane 的圆角一致。
const PANEL_RADIUS: f64 = 14.0;
const MAX_PANELS: usize = 8;

#[repr(C)] #[derive(Clone, Copy)] pub struct Frame { x: f64, y: f64, w: f64, h: f64 }
const PT: Encoding = Encoding::Struct("CGPoint", &[f64::ENCODING, f64::ENCODING]);
const SZ: Encoding = Encoding::Struct("CGSize", &[f64::ENCODING, f64::ENCODING]);
unsafe impl Encode for Frame { const ENCODING: Encoding = Encoding::Struct("CGRect", &[PT, SZ]); }

/// 现在垫着的几块（视图地址）。只在主线程动，窗口活着它们就活着。
static PANELS: Mutex<Vec<usize>> = Mutex::new(Vec::new());

/// 库给整窗贴的那块毛玻璃，没有就是空。
unsafe fn whole(win: *mut AnyObject) -> *mut AnyObject {
    let none = std::ptr::null_mut();
    if win.is_null() { return none }
    let view: *mut AnyObject = msg_send![win, contentView];
    if view.is_null() { return none }
    let frame: *mut AnyObject = msg_send![view, superview];
    let root = if frame.is_null() { view } else { frame };
    msg_send![root, viewWithTag: 91376254isize] // window-vibrancy 给毛玻璃视图定的编号
}

/// 窗口里有没有一块正常的 HUD 毛玻璃；已经分块时整窗那块是故意藏的，也算有。必须在主线程调用；`win` 是 NSWindow 或空。
pub unsafe fn ready(win: *mut AnyObject) -> bool {
    let fx = whole(win);
    if fx.is_null() { return false }
    let (material, blending, hidden): (isize, isize, bool) = (msg_send![fx, material], msg_send![fx, blendingMode], msg_send![fx, isHiddenOrHasHiddenAncestor]);
    material == MATERIAL && blending == 0 && (!hidden || !PANELS.lock().unwrap().is_empty())
}

/// 按页面报的位置（左上角起算的 x、y、宽、高，`width` 是页面总宽）在面板后面垫毛玻璃；报空的就换回整窗一块。
/// 返回现在是不是分块的。任何一步不对都留着整窗那块，页面照旧能看。必须在主线程调用。
#[allow(dead_code)] // tests/glass_native.rs 会单独编这个文件
pub unsafe fn panels(win: *mut AnyObject, rects: &[[f64; 4]], width: f64) -> bool {
    let fx = whole(win);
    if fx.is_null() { return false }
    let parent: *mut AnyObject = msg_send![fx, superview];
    let Some(cls) = AnyClass::get(c"NSVisualEffectView") else { return false };
    let bounds: Frame = msg_send![parent, bounds];
    let sane = rects.len() <= MAX_PANELS && width >= 1.0 && width.is_finite() && bounds.w >= 1.0
        && rects.iter().all(|r| r.iter().all(|n| n.is_finite() && n.abs() < 20_000.0) && r[2] >= 1.0 && r[3] >= 1.0);
    let rects = if sane { rects } else { &[] };
    let mut views = PANELS.lock().unwrap();
    while views.len() > rects.len() {
        let v = views.pop().unwrap() as *mut AnyObject;
        let _: () = msg_send![v, removeFromSuperview];
    }
    let flipped: bool = msg_send![parent, isFlipped];
    let k = bounds.w / width; // 网页缩放过也对得上
    let tallest = rects.iter().map(|r| r[3]).fold(0.0, f64::max);
    let tall_y = rects.iter().find(|r| r[3] == tallest).map_or(0.0, |r| r[1]);
    for (i, r) in rects.iter().enumerate() {
        let (w, h) = (r[2] * k, r[3] * k);
        let y = if flipped { r[1] * k } else { bounds.h - (r[1] + r[3]) * k };
        let frame = Frame { x: r[0] * k, y, w, h };
        let v = match views.get(i) {
            Some(&v) => v as *mut AnyObject,
            None => {
                let v: *mut AnyObject = msg_send![cls, alloc];
                let v: *mut AnyObject = msg_send![v, initWithFrame: frame];
                if v.is_null() { break }
                let _: () = msg_send![v, setMaterial: PANEL_MATERIAL];
                let _: () = msg_send![v, setBlendingMode: 0isize]; // behindWindow
                let _: () = msg_send![v, setState: 1isize];        // active
                let _: () = msg_send![v, setWantsLayer: true];
                let layer: *mut AnyObject = msg_send![v, layer];
                let _: () = msg_send![layer, setMasksToBounds: true];
                let _: () = msg_send![parent, addSubview: v, positioned: 1isize, relativeTo: fx]; // 紧贴整窗那块之上，仍在网页底下
                let _: () = msg_send![v, release];                 // 往后由窗口拿着
                views.push(v as usize);
                v
            }
        };
        // 拖窗口边时先由系统跟着伸缩，等页面报来新位置再对准：都跟着变宽，最高那块跟着变高，它上面的贴顶、下面的贴底
        let above = r[1] < tall_y;
        let keep = if r[3] == tallest { 16usize } else if above != flipped { 8 } else { 32 };
        let _: () = msg_send![v, setFrame: frame];
        let _: () = msg_send![v, setAutoresizingMask: 2usize | keep];
        let layer: *mut AnyObject = msg_send![v, layer];
        let _: () = msg_send![layer, setCornerRadius: PANEL_RADIUS * k];
    }
    if views.len() < rects.len() {
        for v in views.drain(..) { let _: () = msg_send![v as *mut AnyObject, removeFromSuperview]; }
    }
    let split = !views.is_empty();
    let _: () = msg_send![fx, setHidden: split];
    if split {
        // 完全透明的地方系统会把点击漏给后面的窗口；明说一声不要漏，顶上那条才拖得动
        let _: () = msg_send![win, setIgnoresMouseEvents: false];
    }
    let _: () = msg_send![win, invalidateShadow]; // 窗口影子跟着玻璃的形状走
    split
}
