#[cfg(test)]
mod xfs_limits {
    use super::*;
    use std::fs::OpenOptions;
    use std::io::Write;
    use std::os::unix::fs::FileExt;
    use std::time::Duration;
    const SIZE: u64 = 2u64 << 30;
    const QUARTER: u64 = SIZE / 4;
    const CHUNK: usize = 1 << 20;

    fn advise(file: &File, mode: i32) {
        let rc = unsafe { libc::posix_fadvise(file.as_raw_fd(), 0, 0, mode) };
        assert_eq!(rc, 0);
    }

    fn cache_bytes(file: &File) -> u64 {
        resident_ranges(file, SIZE)
            .unwrap()
            .iter()
            .map(|x| x.1)
            .sum()
    }

    fn flush_and_release(file: &File) {
        file.sync_all().unwrap();
        for _ in 0..30 {
            advise(file, libc::POSIX_FADV_DONTNEED);
            if cache_bytes(file) == 0 {
                return;
            }
            std::thread::sleep(Duration::from_millis(30));
        }
        panic!("unexpected residual cache {} bytes", cache_bytes(file));
    }

    fn bytes(ranges: &[(u64, u64)]) -> u64 {
        ranges.iter().map(|x| x.1).sum()
    }

    fn run_case(base: &File, path: &Path, tag: &str, changed: u64, warm_start: u64, warm: u64) {
        let file = OpenOptions::new()
            .create_new(true)
            .read(true)
            .write(true)
            .open(path)
            .unwrap();
        let rc = unsafe { libc::ioctl(file.as_raw_fd(), libc::FICLONE, base.as_raw_fd()) };
        assert_eq!(rc, 0, "FICLONE {}", std::io::Error::last_os_error());
        assert_eq!(file.metadata().unwrap().len(), SIZE);
        let mut buf = vec![0x54u8; CHUNK];
        for pos in (0..changed).step_by(CHUNK) {
            let n = std::cmp::min(changed - pos, CHUNK as u64) as usize;
            file.write_all_at(&buf[..n], pos).unwrap();
        }
        flush_and_release(&file);
        advise(&file, libc::POSIX_FADV_RANDOM);
        for pos in (warm_start..warm_start + warm).step_by(CHUNK) {
            let n = std::cmp::min(warm_start + warm - pos, CHUNK as u64) as usize;
            file.read_exact_at(&mut buf[..n], pos).unwrap();
        }
        let actual = resident_ranges(&file, SIZE).unwrap();
        let dirty = classify_extents(
            &fiemap_extents(&file, 0).unwrap(),
            &fiemap_extents(base, FIEMAP_FLAG_SYNC).unwrap(),
        );
        assert!(dirty.any_base);
        let persisted = coalesce_ranges(dirty.non_base);
        let union = coalesce_ranges([actual.clone(), persisted.clone()].concat());
        println!(
            "INPUT {} cache={:?} private={:?} total={:?}",
            tag, actual, persisted, union
        );
        assert_eq!(bytes(&actual), warm);
        assert_eq!(bytes(&persisted), changed);
        let total = changed + warm - std::cmp::min(changed.saturating_sub(warm_start), warm);
        assert_eq!(bytes(&union), total);
        let got = prepare(path);
        let branch = if warm > QUARTER {
            let err = got.unwrap_err();
            assert_eq!(
                err,
                format!(
                    "{} of the {} clone is resident: dirty set cannot be determined without a sync",
                    warm, SIZE
                )
            );
            "resident-fallback"
        } else if total > QUARTER {
            let err = got.unwrap_err();
            assert_eq!(
                err,
                format!(
                    "dirty set {} bytes covers more than 1/4 of the {} clone",
                    total, SIZE
                )
            );
            "dirty-fallback"
        } else {
            let overlay = got.unwrap().unwrap();
            assert_eq!(overlay.sources.dirty_bytes, total);
            assert_eq!(overlay.sources.dirty, union);
            "overlay"
        };
        println!(
            "LIMIT {}",
            serde_json::json!({"case":tag,"volume_bytes":SIZE,"persisted_bytes":changed,"cache_start":warm_start,"resident_bytes":warm,"union_bytes":total,"path":branch})
        );
        drop(file);
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn quarter_of_two_gib() {
        let dir = PathBuf::from(std::env::var("REFLINK_TEST_DIR").unwrap()).join("boundary");
        std::fs::create_dir(&dir).unwrap();
        let template = dir.join("boundary");
        let page = unsafe { libc::sysconf(libc::_SC_PAGESIZE) } as u64;
        assert_eq!(page, 4096);
        let buf = vec![0xb5u8; CHUNK];
        {
            let mut base = OpenOptions::new()
                .create_new(true)
                .read(true)
                .write(true)
                .open(&template)
                .unwrap();
            for _ in 0..(SIZE / CHUNK as u64) {
                base.write_all(&buf).unwrap();
            }
            flush_and_release(&base);
        }
        let base = File::open(&template).unwrap();
        assert!(prepare(&template).unwrap().is_none());
        let cases = [
            ("cold", 0, 0, 0),
            ("resident-under", 0, 0, QUARTER - page),
            ("resident-at", 0, 0, QUARTER),
            ("resident-over", 0, 0, QUARTER + page),
            ("private-under", QUARTER - page, 0, 0),
            ("private-at", QUARTER, 0, 0),
            ("private-over", QUARTER + page, 0, 0),
            ("overlapping", QUARTER, 0, QUARTER),
            ("adjacent-at", QUARTER / 2, QUARTER / 2, QUARTER / 2),
            ("disjoint-over", QUARTER / 2, SIZE / 2, QUARTER / 2 + page),
        ];
        for (name, private, start, warm) in cases {
            run_case(&base, &dir.join("clone"), name, private, start, warm);
        }
        let mut read = vec![0u8; CHUNK];
        for pos in (0..SIZE).step_by(CHUNK) {
            base.read_exact_at(&mut read, pos).unwrap();
            assert!(read == buf);
        }
        drop(base);
        std::fs::remove_file(&template).unwrap();
        std::fs::remove_dir(&dir).unwrap();
        println!("BASE_UNCHANGED {} {}", SIZE, cases.len());
    }
}
