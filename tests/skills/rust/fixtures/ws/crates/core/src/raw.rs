//! Shared state and async helpers.
use std::sync::Mutex;

pub static COUNTER: Mutex<u32> = Mutex::new(0);

pub const LIMIT: usize = 8;

pub enum Mode {
    Fast,
    Slow,
}

pub struct Wrapper(pub *mut u8);

// SAFETY: the pointer is never dereferenced across threads.
unsafe impl Send for Wrapper {}

pub async fn bump() {
    let guard = COUNTER.lock().unwrap();
    tick().await;
    drop(guard);
}

pub async fn bump_scoped() {
    {
        let mut g = COUNTER.lock().unwrap();
        *g += 1;
    }
    tick().await;
}

async fn tick() {}

pub fn start() {
    tokio::spawn(async { tick().await });
    let handle = tokio::spawn(tick());
    drop(handle);
}
