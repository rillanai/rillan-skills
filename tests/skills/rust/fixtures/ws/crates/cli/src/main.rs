//! Command-line entry point.
use fixture_core::add;

#[tokio::main]
async fn main() {
    println!("{}", add(1, 2));
}

pub fn shown() {}
