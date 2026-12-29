"""Observe a mixed batch via weak references only on the disposable worker."""
from pathlib import Path

cpp = Path("tools/server/server-context.cpp")
source = cpp.read_text()


def insert(anchor, extra, before=False):
    global source
    assert source.count(anchor) == 1, anchor
    source = source.replace(anchor, (extra + anchor) if before else (anchor + extra))


insert("    std::deque<server_media> media;\n", """
    std::weak_ptr<mtmd_batch> recovery_observer;
    bool trace_recovery = false;
    void trace_sample(const char * stage) const {
        if (trace_recovery) {
            SRV_WRN("ROLLBACK_OBS stage=%s media=%d alive=%d tokens=%d has_embd=%d us=%lld\\n",
                stage, (int) media.size(), (int) !recovery_observer.expired(), size(), (int) has_embd(), (long long) ggml_time_us());
        }
    }
""")
insert("            if (batch.view.size() == 0) {\n", """
                if (!batch.media.empty()) {
                    batch.recovery_observer = batch.media.back().batch;
                    batch.trace_recovery = true;
                }
                batch.trace_sample("exception");
                if (slot.lora.size() == 1) {
                    SRV_WRN("ROLLBACK_PRE active=%.3f saved=%.3f start=%d\\n", slot.lora[0].scale, batch.alora_scale, (int) slot.alora_invocation_start);
                }
""")
insert("                batch.slot_batched = slot_batched == &slot ? nullptr : slot_batched;\n", """
                batch.trace_sample("rollback");
""")
insert("                batch.alora_disabled_id = alora_disabled_id;\n", """
                if (slot.lora.size() == 1) {
                    SRV_WRN("ROLLBACK_ADAPTER active=%.3f saved=%.3f\\n", slot.lora[0].scale, batch.alora_scale);
                }
""")
insert('            if (all_idle) {\n', '                batch.trace_sample("idle");\n')
insert('        batch.clear();\n\n        start_waiting_slots();', """
        batch.trace_sample("clear");
        batch.trace_recovery = false;
""")
insert("            slot.prompt.tokens.push_back_placeholder(chunk.get());\n        }\n\n        return true;\n",
       """            const auto added_text = std::count_if(batch.tokens.begin(), batch.tokens.end(), [](const server_batch::token & t) { return !t.media; });
            SRV_WRN("MEDIA_OBS n=%d text=%d\\n", (int) batch.media.size(), (int) added_text);
""", before=True)
cpp.write_text(source)
