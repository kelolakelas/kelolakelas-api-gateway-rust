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
fn python_comparator_regressions() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    assert!(
        Command::new("python3")
            .args(["-B", "ops/local/test_harness.py"])
            .current_dir(root)
            .status()
            .expect("python3 required for comparator regressions")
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
    assert!(root.join("pins/harness.json").is_file());
    assert!(!root.join("pins/proto.json").exists());
    // KEL-247: the harness manifest must cover the three harness contracts and
    // one entry per plan acceptance ID, each with owner and evidence bindings.
    let manifest = fs::read_to_string(root.join("pins/harness.json")).expect("harness manifest");
    for id in [
        "harness.go-vs-go",
        "harness.corrupt-golden",
        "harness.missing-coverage",
    ] {
        assert!(manifest.contains(id));
    }
    assert_eq!(manifest.matches("\"AC-").count(), 5);
    assert!(!manifest.contains("\"owner\": \"\"") && !manifest.contains("\"owner\":\"\""));
    assert!(!manifest.contains("\"evidence\": \"\"") && !manifest.contains("\"evidence\":\"\""));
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
