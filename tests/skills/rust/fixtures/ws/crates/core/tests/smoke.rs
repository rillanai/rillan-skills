pub fn helper() -> u32 {
    1
}

#[test]
fn smoke() {
    assert_eq!(fixture_core::add(helper(), 1), 2);
}
