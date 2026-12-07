//! Packaging regressions only. Runtime acceptance is measured by the isolated
//! collector; never execute the candidate launcher on the host from cargo tests.
use std::{fs, path::Path, process::Command};

#[test]
fn launcher_is_valid_posix_shell() {
    let launcher = Path::new(env!("CARGO_MANIFEST_DIR")).join("ops/local/launcher");
    assert!(
        Command::new("sh")
            .arg("-n")
            .arg(launcher)
            .status()
            .expect("POSIX shell required")
            .success()
    );
}

#[test]
fn bootstrap_packages_only_current_phase_inputs() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("ops/local");
    for name in [
        "pins/fixtures.json",
        "pins/images.json",
        "pins/toolchains.json",
        "compose.yaml",
        "fixture.env.example",
        "README.md",
    ] {
        assert!(!fs::read(root.join(name)).expect(name).is_empty());
    }
    for future in ["pins/harness.json", "pins/proto.json"] {
        assert!(!root.join(future).exists());
    }
}

#[cfg(unix)]
#[test]
fn launcher_is_executable_and_not_a_symlink() {
    use std::os::unix::fs::PermissionsExt;
    let launcher = Path::new(env!("CARGO_MANIFEST_DIR")).join("ops/local/launcher");
    let meta = fs::symlink_metadata(launcher).unwrap();
    assert!(meta.is_file());
    assert_ne!(meta.permissions().mode() & 0o111, 0);
}
