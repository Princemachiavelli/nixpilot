"""Compares the measurements of base.sh in AGNOS and in the NixOS image (baseline/default.nix).

usage: compare.py AGNOS_CONSOLE NIXOS_CONSOLE OUT_DIR
Writes OUT_DIR/report.md and OUT_DIR/results.json. Exit 1 when the NixOS image is worse than AGNOS by more than the
limits below (KVM timing has noise: the limits leave room for it).
"""

import json
import re
import sys

# limits: NixOS against AGNOS
BOOT_FACTOR, BOOT_SLACK_US = 1.25, 2_000_000
MEM_FACTOR, MEM_SLACK_KB = 1.15, 32 * 1024
APP_IDLE_SLACK_PCT = 2.0
LAT_MAX_FACTOR, LAT_MAX_SLACK_US = 2.0, 200
LAT_P99_FACTOR, LAT_P99_SLACK_US = 2.0, 50
APP_CPUS = [f"cpu{i}" for i in range(2, 8)]


def parse(path):
    r = {
        "blame": [],
        "units": [],
        "procs_off": {},
        "idle_busy": {},
        "idle_procs": [],
        "lat-idle": {},
        "lat-load": {},
        "err": [],
    }
    seen = set()
    with open(path, errors="replace") as f:
        for line in f:
            m = re.search(r"nixpilot-base: (.*)", line)
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            key, _, rest = m.group(1).strip().partition(" ")
            v = rest.split()
            if key == "state":
                r["state"] = rest
            elif key == "image":
                r["image"] = rest
            elif key == "boot-us" and len(v) == 2:
                r["userspace_us"], r["finish_us"] = int(v[0]), int(v[1])
            elif key == "blame":
                r["blame"].append(rest)
            elif key == "mem-kb":
                r["mem"] = dict(zip(v[0::2], map(int, v[1::2])))
            elif key == "unit":
                r["units"].append(rest)
            elif key == "proc-cpus":
                # the name without the version: python3.12 (NixOS) is python (AGNOS)
                r["procs_off"].setdefault(re.sub(r"[0-9.]+$", "", v[0]), set()).add(
                    v[1]
                )
            elif key == "procs":
                r["procs"] = dict(zip(v[0::2], map(int, v[1::2])))
            elif key == "idle-busy-pct":
                r["idle_busy"][v[0]] = float(v[1])
            elif key == "idle-proc-ms":
                r["idle_procs"].append((int(v[0]), v[1]))
            elif key in ("lat-idle", "lat-load"):
                if "error" in v:
                    r["err"].append(f"{key}: {rest}")
                elif v and v[0] == "cpu":
                    r[key][v[1]] = dict(zip(v[2::2], map(int, v[3::2])))
            elif key == "load-cpus":
                r["load_cpus"] = rest
            elif key == "load-stop-s":
                r["load_stop_s"] = int(v[0])
            elif key == "err":
                r["err"].append(rest)
            elif key == "done":
                r["done"] = True
    return r


def avg(d, keys):
    vals = [d[k] for k in keys if k in d]
    return sum(vals) / len(vals) if vals else 0.0


def main():
    a, n, out = parse(sys.argv[1]), parse(sys.argv[2]), sys.argv[3]
    fails, rows = [], []

    def row(name, av, nv, limit, ok):
        rows.append((name, av, nv, limit, "ok" if ok else "**worse**"))
        if not ok:
            fails.append(name)

    for img, r in (("AGNOS", a), ("NixOS", n)):
        if not r.get("done"):
            fails.append(f"{img}: the measurements did not finish")
    if fails:
        print("\n".join(fails))
        sys.exit(1)

    lim = a["finish_us"] * BOOT_FACTOR + BOOT_SLACK_US
    row(
        "boot end (s after the kernel start)",
        f"{a['finish_us'] / 1e6:.1f}",
        f"{n['finish_us'] / 1e6:.1f}",
        f"{lim / 1e6:.1f}",
        n["finish_us"] <= lim,
    )
    lim = a["mem"]["used"] * MEM_FACTOR + MEM_SLACK_KB
    row(
        "memory used after the boot (MiB)",
        a["mem"]["used"] // 1024,
        n["mem"]["used"] // 1024,
        int(lim // 1024),
        n["mem"]["used"] <= lim,
    )
    rows.append(
        (
            "processes (background CPUs 0,1)",
            f"{a['procs']['total']} ({a['procs']['background']})",
            f"{n['procs']['total']} ({n['procs']['background']})",
            "",
            "info",
        )
    )
    rows.append(("running services", len(a["units"]), len(n["units"]), "", "info"))
    rows.append(
        (
            "stop of the loaded background service (s)",
            a.get("load_stop_s"),
            n.get("load_stop_s"),
            "",
            "info",
        )
    )
    ab, nb = (
        avg(a["idle_busy"], ["cpu0", "cpu1"]),
        avg(n["idle_busy"], ["cpu0", "cpu1"]),
    )
    rows.append(("idle CPU use, CPUs 0,1 (%)", f"{ab:.1f}", f"{nb:.1f}", "", "info"))
    aa, na = avg(a["idle_busy"], APP_CPUS), avg(n["idle_busy"], APP_CPUS)
    row(
        "idle CPU use, CPUs 2-7 (%)",
        f"{aa:.1f}",
        f"{na:.1f}",
        f"{aa + APP_IDLE_SLACK_PCT:.1f}",
        na <= aa + APP_IDLE_SLACK_PCT,
    )
    # placement: NixOS must not have processes off the background CPUs that AGNOS keeps on them
    extra = sorted(set(n["procs_off"]) - set(a["procs_off"]))
    row(
        "processes off CPUs 0,1 that AGNOS has on them",
        "-",
        ", ".join(extra) or "none",
        "none",
        not extra,
    )
    for kind in ("lat-idle", "lat-load"):
        for cpu in sorted(set(a[kind]) | set(n[kind])):
            av, nv = a[kind].get(cpu), n[kind].get(cpu)
            if not av or not nv:
                row(f"{kind} cpu{cpu}", av, nv, "", False)
                continue
            lim = max(av["max"] * LAT_MAX_FACTOR, av["max"] + LAT_MAX_SLACK_US)
            row(
                f"{kind} cpu{cpu} max (us)",
                av["max"],
                nv["max"],
                int(lim),
                nv["max"] <= lim,
            )
            lim = max(av["p99"] * LAT_P99_FACTOR, av["p99"] + LAT_P99_SLACK_US)
            row(
                f"{kind} cpu{cpu} p99 (us)",
                av["p99"],
                nv["p99"],
                int(lim),
                nv["p99"] <= lim,
            )
    for img, r in (("AGNOS", a), ("NixOS", n)):
        for e in r["err"]:
            fails.append(f"{img} error: {e}")

    md = [
        "# AGNOS against the NixOS image\n",
        f"- AGNOS: {a.get('image')}, {a.get('state')}",
        f"- NixOS: {n.get('image')}, {n.get('state')}",
        f"- background load on CPUs: AGNOS {a.get('load_cpus')}, NixOS {n.get('load_cpus')}\n",
        "| measurement | AGNOS | NixOS | limit | result |",
        "|---|---|---|---|---|",
    ]
    md += [f"| {r[0]} | {r[1]} | {r[2]} | {r[3]} | {r[4]} |" for r in rows]
    for img, r in (("AGNOS", a), ("NixOS", n)):
        md.append(f"\n## {img}\n")
        md.append(
            "Processes off CPUs 0,1: "
            + (
                ", ".join(
                    f"{k} ({'/'.join(sorted(v))})"
                    for k, v in sorted(r["procs_off"].items())
                )
                or "none"
            )
        )
        md.append(
            "\nMost CPU time when idle (ms in 60 s): "
            + ", ".join(f"{c} {ms}" for ms, c in r["idle_procs"])
        )
        md.append(
            "\nslowest units (systemd-analyze blame):\n\n```\n"
            + "\n".join(r["blame"])
            + "\n```"
        )
        md.append("running services: " + " ".join(r["units"]))
    if fails:
        md.append("\n**Worse than AGNOS:** " + "; ".join(fails))
    report = "\n".join(md) + "\n"
    with open(f"{out}/report.md", "w") as f:
        f.write(report)
    with open(f"{out}/results.json", "w") as f:
        json.dump({"agnos": a, "nixos": n, "fails": fails}, f, default=sorted, indent=1)
    print(report)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
