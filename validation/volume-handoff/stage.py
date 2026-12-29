from pathlib import Path
import os,textwrap
assert os.environ['GITHUB_REPOSITORY']=='lilong555/fast-sandbox'
src=Path('sdk/rust/lib/context/local/sandbox/mod.rs')
text=src.read_text()
needle='        let started = async {'
assert text.count(needle)==1
assert text.index('drop(named_volume_locks);')<text.index(needle)
src.write_text(text.replace(needle,'''        #[cfg(test)]
        if name == "handoff-sample" {
            let gate = self.sandboxes_dir().join(name).join("release-boot");
            tokio::time::timeout(std::time::Duration::from_secs(6), async {
                while !gate.is_file() {
                    tokio::time::sleep(std::time::Duration::from_millis(5)).await;
                }
            }).await.unwrap();
        }
'''+needle))
src=Path("sdk/rust/lib/sandbox/modify/local.rs")
text=src.read_text()
needle='    #[tokio::test]\n    async fn restart_does_not_restore_over_a_pending_replacement()'
assert text.count(needle)==1
src.write_text(text.replace(needle,textwrap.indent(Path(__file__).with_name('boot.rs').read_text(),'    ')+'\n'+needle))
