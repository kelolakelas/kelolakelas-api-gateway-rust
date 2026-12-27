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

#[test]
fn descriptor_pin_matches_reviewed_go_snapshot() {
    use kelolakelas_api_gateway_rust::PINNED_DESCRIPTOR_DIGEST;

    assert_eq!(PINNED_DESCRIPTOR_DIGEST.len(), 64);
    assert!(
        PINNED_DESCRIPTOR_DIGEST
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    );
    assert_eq!(
        PINNED_DESCRIPTOR_DIGEST,
        "801ea85a74e01c1e1de6481e493e5324e6af7337bf82d360395a39c50c08c830"
    );
    let manifest: serde_json::Value =
        serde_json::from_str(include_str!("../ops/local/pins/proto.json")).unwrap();
    assert_eq!(manifest["version"].as_str(), Some("kel.proto-manifest/v1"));
    assert_eq!(
        manifest["canonical"]["digest"].as_str(),
        Some(PINNED_DESCRIPTOR_DIGEST)
    );
}

#[test]
fn launcher_249_declares_only_the_input_only_proto_operation() {
    // Static text check only: never execute the candidate launcher on host.
    let launcher =
        fs::read_to_string(Path::new(env!("CARGO_MANIFEST_DIR")).join("ops/local/launcher"))
            .unwrap();
    assert!(launcher.contains(
        r#"'{"version":"kel.proto-inputs/v1","server":"kel-proto-server","client":"kel-proto-client","sql":"kel-proto-sql"}'"#
    ));
    assert!(launcher.contains(r#"proto_ops=',"proto-inputs"'"#));
    for removed in [
        "proto-rpc",
        "proto-sql",
        "proto-linux",
        "proto-acceptance",
        "proto-macos-arm64",
    ] {
        // Quoted capability entries and case labels; `kel-proto-sql` is a
        // legitimate bin name and must not trip this check.
        for form in [
            format!("\"{removed}\""),
            format!("{removed}|"),
            format!("{removed})"),
        ] {
            assert!(!launcher.contains(&form), "{form} must not return");
        }
    }
    assert!(!launcher.contains("KEL_PROTO_MEASUREMENT"));
    // The named bins must be real Cargo targets of the owning crates.
    assert!(
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("src/bin/kel-proto-client.rs")
            .is_file()
    );
}

#[test]
fn launcher_236_integration_inputs_match_inventory() {
    // Static text check only: never execute the candidate launcher on host.
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let launcher = fs::read_to_string(root.join("ops/local/launcher")).unwrap();
    let inventory: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(root.join("ops/local/inventory.json")).unwrap())
            .unwrap();
    let ids = [
        "drain-active-http",
        "drain-active-ws",
        "timeout-active",
        "nextjs-roundtrip",
        "config-limits",
        "coverage-audit",
    ]
    .map(|name| format!("gateway.integration.{name}"));
    let record = serde_json::json!({
        "version": "kel.leaf-inputs/v1", "issue": "KEL-236",
        "binary": "kel-gateway", "contracts": ids,
    });
    let printed = launcher
        .lines()
        .find(|line| line.contains(r#""issue":"KEL-236""#))
        .and_then(|line| line.split('\'').nth(3))
        .expect("integration-inputs record");
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(printed).unwrap(),
        record
    );
    assert!(launcher.contains("if [ \"$operation\" = integration-inputs ]; then"));
    let rows = inventory["integrationContracts"].as_array().unwrap();
    assert_eq!(rows.len(), ids.len());
    for (row, id) in rows.iter().zip(&ids) {
        assert_eq!(
            row,
            &serde_json::json!({"id": id, "issue": "KEL-236", "owner": "api-gateway-rust"})
        );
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

#[test]
fn service_leaf_inputs_match_owned_inventory() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("ops/local");
    let inventory: serde_json::Value =
        serde_json::from_slice(&fs::read(root.join("inventory.json")).unwrap()).unwrap();
    let launcher = fs::read_to_string(root.join("launcher")).unwrap();
    for (issue, section, binary) in [
        ("KEL-243", "identityRuntimeContracts", "identity-server"),
        ("KEL-256", "contracts", "billing-server"),
        ("KEL-278", "grpcContracts", "identity-server"),
        ("KEL-261", "contracts", "billing-server"),
        ("KEL-237", "chatIntegrationContracts", "chat-server"),
        ("KEL-257", "contracts", "identity-server"),
        ("KEL-266", "contracts", "billing-server"),
        ("KEL-255", "contracts", "identity-server"),
        ("KEL-265", "contracts", "billing-server"),
        ("KEL-252", "contracts", "identity-server"),
        ("KEL-260", "billingInvoiceContracts", "billing-server"),
    ] {
        let line = launcher
            .lines()
            .find(|line| line.contains(&format!("\"issue\":\"{issue}\"")))
            .unwrap();
        let inputs: serde_json::Value = serde_json::from_str(
            line.split_once(" '{")
                .map(|(_, json)| format!("{{{}", json.trim_end_matches('\'')))
                .unwrap()
                .as_str(),
        )
        .unwrap();
        let mut ids: Vec<_> = inventory[section]
            .as_array()
            .unwrap()
            .iter()
            .filter(|row| row["issue"] == issue)
            .map(|row| &row["id"])
            .collect();
        if issue == "KEL-265" {
            ids.extend(
                inventory["billingCallbackContracts"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|row| &row["id"]),
            );
            assert_eq!(ids.len(), 2);
        }
        if issue == "KEL-257" {
            assert_eq!(ids.len(), 15);
        }
        if issue == "KEL-266" {
            assert_eq!(ids.len(), 12);
        }
        if issue == "KEL-255" {
            assert_eq!(ids.len(), 25);
        }
        if issue == "KEL-237" {
            assert_eq!(ids.len(), 6);
        }
        if issue == "KEL-261" {
            ids.extend(
                inventory["billingInternalContracts"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|row| &row["id"]),
            );
            ids.extend(
                inventory["billingInvoiceContracts"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .filter(|row| row["priorGoCapture"] == "KEL-261")
                    .map(|row| &row["id"]),
            );
            assert_eq!(ids.len(), 10);
        }
        if issue == "KEL-252" {
            ids.extend(
                inventory["identityInternalContracts"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|row| &row["id"]),
            );
            assert_eq!(ids.len(), 11);
        }
        if issue == "KEL-260" {
            assert_eq!(ids.len(), 4);
        }
        if issue == "KEL-278" {
            assert_eq!(ids.len(), 7);
        }
        assert_eq!(inputs["binary"], binary);
        assert_eq!(inputs["contracts"], serde_json::json!(ids));
    }
}
