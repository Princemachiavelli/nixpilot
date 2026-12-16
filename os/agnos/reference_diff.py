#!/usr/bin/env python3
# Compares two unpacked AGNOS releases (reference.nix outputs). Usage:
#   reference_diff.py <ref a> <ref b> <agnos.json a> <agnos.json b> <kernel a> <kernel b>
import json
import sys
from pathlib import Path

ra, rb, ja, jb, ka, kb = (Path(p) for p in sys.argv[1:7])


def lines(p: Path) -> list[str]:
    return p.read_text().splitlines() if p.exists() else []


def boot_fields(r: Path) -> dict[str, str]:
    out = {}
    for line in lines(r / "boot.txt"):
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def manifest(r: Path) -> dict[str, tuple[str, ...]]:
    # type, mode, size, link target by path
    out = {}
    for line in lines(r / "manifest.tsv"):
        t, m, s, p, l = (line.split("\t") + [""] * 5)[:5]
        out[p] = (t, m, s, l)
    return out


def listing(title: str, items: list[str], limit: int = 60) -> None:
    print(f"\n{title} ({len(items)})\n")
    for i in items[:limit]:
        print(f"- `{i}`")
    if len(items) > limit:
        print(f"- ... {len(items) - limit} more")


print("# AGNOS releases: a against b\n")
print("| | a | b |\n|---|---|---|")
print(
    f"| VERSION | {(ra / 'VERSION').read_text().strip()} | {(rb / 'VERSION').read_text().strip()} |"
)
print(f"| kernel | {ka.read_text().strip()[:100]} | {kb.read_text().strip()[:100]} |")
boot_a, boot_b = boot_fields(ra), boot_fields(rb)
for k in sorted(set(boot_a) | set(boot_b)):
    if boot_a.get(k) != boot_b.get(k):
        print(
            f"| boot.img {k} | {boot_a.get(k, '')[:100]} | {boot_b.get(k, '')[:100]} |"
        )

print("\n## agnos.json\n")
ea = {p["name"]: p for p in json.loads(ja.read_text())}
eb = {p["name"]: p for p in json.loads(jb.read_text())}
print("| partition | same image | a url | b url |\n|---|---|---|---|")
for n in sorted(set(ea) | set(eb)):
    pa, pb = ea.get(n, {}), eb.get(n, {})
    same = "yes" if pa.get("hash_raw") == pb.get("hash_raw") else "no"
    print(
        f"| {n} | {same} | {pa.get('url', '-').split('/')[-1][:50]} | {pb.get('url', '-').split('/')[-1][:50]} |"
    )

ma, mb = manifest(ra), manifest(rb)
print("\n## System image files\n")
print(f"a: {len(ma)} paths, b: {len(mb)} paths")
only_a = sorted(set(ma) - set(mb))
only_b = sorted(set(mb) - set(ma))
changed = sorted(p for p in set(ma) & set(mb) if ma[p] != mb[p] and ma[p][0] == "f")


# grouped by top directories, the full lists are long
def top(paths: list[str], depth: int = 3) -> list[str]:
    counts: dict[str, int] = {}
    for p in paths:
        k = "/".join(p.split("/")[: depth + 1])
        counts[k] = counts.get(k, 0) + 1
    return [f"{k} ({c})" for k, c in sorted(counts.items(), key=lambda kv: -kv[1])]


listing("Only in a (by directory)", top(only_a))
listing("Only in b (by directory)", top(only_b))
listing("Files that differ in size or mode (by directory)", top(changed))

ua, ub = set(lines(ra / "enabled-units.tsv")), set(lines(rb / "enabled-units.tsv"))
listing("Enabled units only in a", sorted(ua - ub))
listing("Enabled units only in b", sorted(ub - ua))


def venv(r: Path) -> dict[str, str]:
    out = {}
    for line in lines(r / "venv-packages.txt"):
        name, _, ver = line.rpartition("-")
        out[name.lower()] = ver
    return out


va, vb = venv(ra), venv(rb)
listing("venv packages only in a", sorted(f"{n} {va[n]}" for n in set(va) - set(vb)))
listing("venv packages only in b", sorted(f"{n} {vb[n]}" for n in set(vb) - set(va)))
listing(
    "venv packages with other versions",
    sorted(f"{n} {va[n]} -> {vb[n]}" for n in set(va) & set(vb) if va[n] != vb[n]),
)
