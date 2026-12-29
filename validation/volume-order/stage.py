from pathlib import Path
import os,sys,textwrap
assert os.environ.get('GITHUB_REPOSITORY')=='lilong555/fast-sandbox'
name=sys.argv[1]
source=Path('sdk/rust/lib/sandbox/modify/local.rs')
test=Path(__file__).with_name('probe.rs').read_text()
if name=='release':
    assert 'named_volume_locks: Some(reserved),' in test
    test=test.replace('named_volume_locks: Some(reserved),','')
needle='    #[tokio::test]\n    async fn restart_does_not_restore_over_a_pending_replacement()'
s=source.read_text()
assert s.count(needle)==1
source.write_text(s.replace(needle,textwrap.indent(test,'    ')+'\n'+needle))
