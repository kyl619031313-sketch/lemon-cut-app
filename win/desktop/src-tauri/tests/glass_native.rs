#[cfg(target_os = "macos")]
include!("glass_mac.inc");

#[cfg(not(target_os = "macos"))]
fn main() {}
