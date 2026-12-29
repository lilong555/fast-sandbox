#[cfg(unix)]
#[tokio::test]
async fn volume_restart_schedule_probe() {
    use std::time::Duration;
    for (kind, count) in [
        ("uncontended", 2),
        ("start-ahead", 2),
        ("same-turn-start", 8),
        ("same-turn-modify", 8),
        ("modify-ahead", 2),
    ] {
        for iteration in 0..count {
            let root = tempfile::tempdir_in("/tmp").unwrap();
            let backend = backend_with_runtime(root.path(), None).await;
            let local = backend.as_local().unwrap();
            let fs = root.path().join("rootfs");
            std::fs::create_dir_all(&fs).unwrap();
            std::fs::create_dir_all(local.sandboxes_dir().join("api")).unwrap();
            std::fs::create_dir_all(local.volume_path("data")).unwrap();
            insert_directory_volume(local, "data").await;
            let marker = local.volume_path("data").join("record");
            std::fs::write(&marker, b"stable").unwrap();
            let config = SandboxBuilder::new("api")
                .image(fs.to_str().unwrap())
                .volume("/data", |m| m.named("data"))
                .build()
                .await
                .unwrap();
            insert_stopped_sandbox(&backend, &config).await;
            let before = backend
                .sandbox_ops()
                .get(backend.clone(), "api")
                .await
                .unwrap();
            let mut target = config.clone();
            target
                .spec
                .labels
                .insert("release".into(), "pending".into());
            let reservations = lock_named_volumes(local, &target, Some(&config))
                .await
                .unwrap();
            let transition_timeout = Some(RESTART_TRANSITION_TIMEOUT);
            let saved = persist_desired_config(
                &backend,
                &before,
                &target,
                &config.spec.mounts,
                ExpectedSandboxState::StoppedForRestart,
                transition_timeout,
            )
            .await
            .unwrap();
            let expected = saved.clone();
            assert_ne!(expected, before.config_json());

            let start_time = std::time::Instant::now();
            let attempts = std::cell::Cell::new(0);
            let modify = async {
                if kind == "start-ahead" {
                    tokio::time::sleep(Duration::from_millis(75)).await;
                }
                let began = start_time.elapsed().as_micros();
                let restart = start_or_restore(
                    &backend,
                    &before,
                    saved,
                    DiskReservations::default(),
                    transition_timeout,
                    |disk_reservations, expected_config| {
                        attempts.set(attempts.get() + 1);
                        let handle = &before;
                        let ctx = &backend;
                        let reserved = reservations.as_slice();
                        async move {
                            let _ = reserved;
                            start_after_modify(
                                ctx,
                                handle,
                                SpawnMode::Detached,
                                SandboxStartOptions {
                                    transition_timeout,
                                    disk_reservations,
                                    expected_config: Some(&expected_config),
                                    named_volume_locks: Some(reserved),
                                },
                            )
                            .await
                        }
                    },
                )
                .await;
                let err = restart.err().expect("fixture launch fails").to_string();
                let done = start_time.elapsed().as_micros();
                let row =
                    crate::sandbox::load_sandbox_record(local.db().await.unwrap().read(), "api")
                        .await
                        .unwrap();
                let old = row.config == before.config_json();
                let pending = row.config == expected;
                drop(reservations);
                (began, done, old, pending, err)
            };
            let contender = async {
                if kind == "uncontended" {
                    return (0, 0);
                }
                if kind == "modify-ahead" {
                    tokio::time::sleep(Duration::from_millis(75)).await;
                }
                let begin = start_time.elapsed().as_micros();
                let result = backend
                    .sandbox_ops()
                    .start_detached(backend.clone(), "api")
                    .await;
                assert!(result.is_err());
                (begin, start_time.elapsed().as_micros())
            };
            let ((start, finish, restored, pending, err), (cstart, cend)) =
                tokio::time::timeout(Duration::from_secs(35), async {
                    if kind == "same-turn-start" || kind == "start-ahead" {
                        let (c, m) = tokio::join!(biased; contender, modify);
                        (m, c)
                    } else {
                        tokio::join!(biased; modify, contender)
                    }
                })
                .await
                .expect("both operations must complete");
            let row = backend
                .sandbox_ops()
                .get(backend.clone(), "api")
                .await
                .unwrap();
            let after = row.config_json() == before.config_json();
            let retry_timeouts = err
                .matches("timed out waiting for a concurrent lifecycle operation")
                .count();
            assert_eq!(row.status_snapshot(), SandboxStatus::Stopped);
            assert_eq!(std::fs::read(&marker).unwrap(), b"stable");
            assert!(restored || pending);
            if kind == "uncontended" {
                assert!(restored && after && attempts.get() == 2, "{err}");
            }
            let post_release = tokio::time::timeout(
                Duration::from_secs(3),
                crate::volume::remove_local(backend.clone(), "data"),
            )
            .await
            .unwrap();
            post_release.unwrap();
            assert!(!marker.exists());
            println!(
                "VOLUME_CASE {}",
                serde_json::json!({
                    "kind":kind,"iteration":iteration,"attempts":attempts.get(),
                    "restored_before_release":restored,"requested_before_release":pending,
                    "restored_after_competitor":after,"timeouts":retry_timeouts,
                    "modify_start_us":start,"modify_done_us":finish,
                    "start_begin_us":cstart,"start_end_us":cend,
                    "status":"Stopped","marker_intact":true,"removed_afterwards":true
                })
            );
        }
    }
}
