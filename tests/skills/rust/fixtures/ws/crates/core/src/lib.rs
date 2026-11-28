//! Core library for the fixture workspace.

/// Adds two numbers.
///
/// ```
/// assert_eq!(fixture_core::add(1, 2), 3);
/// ```
///
/// ```text
/// not a doctest
/// ```
pub fn add(a: u32, b: u32) -> u32 {
    a + b
}

pub struct Widget {
    pub id: u32,
}

/// Something with an area.
pub trait Shape {
    fn area(&self) -> f64;
}

impl Widget {
    /// Makes a widget.
    pub fn new(id: u32) -> Self {
        Widget { id }
    }

    fn private(&self) {}
}

#[macro_export]
macro_rules! square {
    ($x:expr) => {
        $x * $x
    };
}

#[cfg(feature = "fancy")]
pub fn fancy() -> &'static str {
    "pub fn not_an_item() { unsafe { } }"
}

pub mod raw;

pub(crate) fn hidden_helper() {}

// unsafe { this comment must not count }
/* pub fn commented_out() {} unsafe { } */

pub fn read_first(v: &[u8]) -> u8 {
    // SAFETY: callers pass a non-empty slice.
    unsafe { *v.as_ptr() }
}

pub fn read_unchecked(v: &[u8]) -> u8 {
    unsafe { *v.as_ptr() }
}

/// Reads through a raw pointer.
///
/// # Safety
/// `p` must be valid for reads.
pub unsafe fn deref(p: *const u8) -> u8 {
    // SAFETY: forwarded from the caller's contract.
    unsafe { *p }
}

pub fn label() -> usize {
    let _quote = '"';
    let s = r#"unsafe { "quoted" } pub fn fake() {}"#;
    s.len()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adds() {
        assert_eq!(add(1, 2), 3);
    }
}
