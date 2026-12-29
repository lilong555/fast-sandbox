#[cfg(unix)]
#[tokio::test]
async fn named_volume_handoff_during_boot() {
    for run in 0..3 {
        let root = tempfile::tempdir_in("/tmp").unwrap();
        let backend = backend_with_runtime(root.path(), None).await;
        let local = backend.as_local().unwrap();
        let db = local.db().await.unwrap();
        let fs = root.path().join("rootfs");
        let name = "handoff-sample";
        std::fs::create_dir_all(&fs).unwrap();
        std::fs::create_dir_all(local.sandboxes_dir().join(name)).unwrap();
        std::fs::create_dir_all(local.volume_path("data")).unwrap();
        insert_directory_volume(local, "data").await;
        let marker = local.volume_path("data").join("record");
        std::fs::write(&marker, b"stable").unwrap();
        let config = SandboxBuilder::new(name)
            .image(fs.to_str().unwrap())
            .volume("/data", |m| m.named("data"))
            .build()
            .await
            .unwrap();
        insert_stopped_sandbox(&backend, &config).await;
        let gate = local.sandboxes_dir().join(name).join("release-boot");
        let boot = async {
            let result = backend
                .sandbox_ops()
                .start_detached(backend.clone(), name)
                .await;
            assert!(result.is_err(), "fixture launch fails");
        };
        let during = async {
            tokio::time::timeout(Duration::from_secs(5), async {
                loop {
                    let row = crate::sandbox::load_sandbox_record(db.read(), name)
                        .await
                        .unwrap();
                    if row.status == SandboxStatus::Starting {
                        break;
                    }
                    tokio::time::sleep(Duration::from_millis(5)).await;
                }
            })
            .await
            .unwrap();
            let started = Instant::now();
            let removal = tokio::time::timeout(
                Duration::from_secs(2),
                crate::volume::remove_local(backend.clone(), "data"),
            )
            .await
            .unwrap();
            let rejected_after = started.elapsed().as_micros();
            let error = removal.unwrap_err();
            assert!(
                error.to_string().contains("attached to active sandbox"),
                "{error}"
            );
            assert_eq!(std::fs::read(&marker).unwrap(), b"stable");
            assert_eq!(
                crate::sandbox::load_sandbox_record(db.read(), name)
                    .await
                    .unwrap()
                    .status,
                SandboxStatus::Starting
            );
            std::fs::write(gate, b"ok").unwrap();
            rejected_after
        };
        let (_, rejected_after) = tokio::join!(boot, during);
        let row = crate::sandbox::load_sandbox_record(db.read(), name)
            .await
            .unwrap();
        assert_eq!(row.status, SandboxStatus::Stopped);
        assert_eq!(std::fs::read(&marker).unwrap(), b"stable");
        crate::volume::remove_local(backend.clone(), "data")
            .await
            .unwrap();
        assert!(!marker.exists());
        println!(
            "HANDOFF {}",
            serde_json::json!({"run":run,"rejected_us":rejected_after,"starting":true,"data_kept":true,"stopped":true,"removed":true})
        );
    }
}
