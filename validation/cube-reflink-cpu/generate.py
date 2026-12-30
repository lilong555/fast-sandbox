"""Prepare the existing KVM guest witness for a 2 GiB VM on a 3 GiB external volume."""

from pathlib import Path


def replace_once(text, old, new):
    assert text.count(old) == 1, old
    return text.replace(old, new)


original = Path(__file__).resolve().parents[1] / "cube-overlay"
guest = (original / "guest.py").read_text()
guest = guest[: guest.index("def main(root):")]
guest = replace_once(
    guest, "SIZE = 2 << 30\nQUARTER = SIZE // 4", "RAM = 2 << 30\nSIZE = 3 << 30\nQUARTER = RAM // 4"
)
guest = replace_once(guest, 'state["memory_actual_size"] == SIZE', 'state["memory_actual_size"] == RAM')
guest = replace_once(guest, '"boot=1",', '"boot=2,topology=1:2:1:1",')
guest = replace_once(
    guest,
    '    if tag == "disabled":\n        env["CUBE_VMM_REFLINK_OVERLAY_RESTORE"] = "0"',
    '    if tag.startswith(("immediate-", "evicted-")):\n        env["CUBE_VMM_REFLINK_OVERLAY_RESTORE"] = "1"',
)
guest = replace_once(
    guest,
    '    assert "panic:" not in text',
    """    assert set(re.findall(r"GUEST_CPUS (\\d+)",text))=={"2"}
    assert "panic:" not in text""",
)
start = guest.index("        match = re.search(", guest.index("def branch("))
end = guest.index('    if expected in ("disabled"', start)
guest = (
    guest[:start]
    + """        error=rejected[0]
        assert f"of the {SIZE} clone (layout {RAM} bytes)" in error, error
        if expected=="resident":
            assert error.startswith("more than 1/4") and "is resident" in error,error
        else:
            n=int(re.match(r"dirty set (\\d+) bytes covers more than 1/4",error)[1])
            assert QUARTER < n <= SIZE//4
        return dict(path="fallback",reason=error)
"""
    + guest[end:]
)
compile(guest, "guest.py", "exec")
Path("guest.py").write_text(guest)
pressure = (original / "pressure.py").read_text()
pressure = replace_once(
    pressure, 'paused = objects / "paused"', 'paused = objects / "obj-snap-first-memory"'
)
pressure = replace_once(
    pressure, 'for mode in ("immediate", "evicted"):', 'for mode in ("immediate", "evicted", "default"):'
)
pressure = replace_once(pressure, 'if mode == "evicted":', 'if mode != "immediate":')
pressure = replace_once(
    pressure,
    "            result.update(branch(log, mode_expected))",
    """            if mode == "default":
                mode_expected = "disabled"
            if mode == "immediate" and n == 576:
                assert QUARTER < cached <= SIZE//4
            result.update(branch(log,mode_expected))""",
)
pressure = replace_once(
    pressure,
    "            guest_hash=digest,\n            image=",
    "            guest_hash=digest,\n            online=2, memory=2<<30, volume=SIZE,\n            image=",
)
compile(pressure, "pressure.py", "exec")
Path("pressure.py").write_text(pressure)
init = replace_once(
    (original / "init.go").read_text(),
    "for tick := uint64(1); ; tick++ {",
    'for tick := uint64(1); ; tick++ {\n\t\tfmt.Printf("GUEST_CPUS %d\\n", runtime.NumCPU())',
)
Path("init.go").write_text(init)
