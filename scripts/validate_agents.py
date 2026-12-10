#!/usr/bin/env python3
"""Validate configs/agents.yaml and optionally print a Mermaid org chart.

What it does: loads the roster (PyYAML if installed, otherwise a tiny built-in reader for this file's restricted format),
checks required fields, unique slugs, that every reports_to resolves to a known slug (or 'producer'), that every
prompt file exists, that statuses are valid, and that the reporting graph has no cycles.
Used by: any contributor or CI job. Run from the repo root.
Origin: written for this repo (new, small runnable example; not an agent-run script).

Usage: python3 scripts/validate_agents.py [--mermaid]
"""
import os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQUIRED = ["slug", "name", "title", "role", "chain", "reports_to", "reviewed_by", "plugins", "status", "prompt"]

def parse_scalar(v):
    v = v.strip()
    if v.startswith('"') and v.endswith('"'): return v[1:-1]
    return v

def parse_inline_list(v):
    inner = v.strip()[1:-1].strip()
    if not inner: return []
    return [parse_scalar(x) for x in re.findall(r'"[^"]*"|[^,]+', inner) if x.strip()]

def load(path):
    try:
        import yaml  # type: ignore
        return yaml.safe_load(open(path))
    except ImportError:
        pass
    data, cur = {"agents": []}, None
    for raw in open(path):
        line = raw.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"): continue
        if line.startswith("agents:"): continue
        if re.match(r"^\S", line):
            k, v = line.split(":", 1); data[k.strip()] = parse_scalar(v); continue
        m = re.match(r"^\s*- (\w+):\s*(.*)$", line)
        if m:
            cur = {}; data["agents"].append(cur); k, v = m.groups()
        else:
            m = re.match(r"^\s+(\w+):\s*(.*)$", line)
            if not m: continue
            k, v = m.groups()
        cur[k] = parse_inline_list(v) if v.strip().startswith("[") else parse_scalar(v)
    return data

def validate(data):
    errs, agents = [], data["agents"]
    slugs = [a.get("slug") for a in agents]
    if len(set(slugs)) != len(slugs): errs.append("duplicate slugs")
    for a in agents:
        for f in REQUIRED:
            if f not in a: errs.append(f"{a.get('slug')}: missing {f}")
        if a.get("status") not in ("active", "dormant"): errs.append(f"{a.get('slug')}: bad status {a.get('status')}")
        if a.get("reports_to") not in slugs + ["producer"]: errs.append(f"{a.get('slug')}: reports_to {a.get('reports_to')} unknown")
        if not os.path.exists(os.path.join(ROOT, a.get("prompt", "missing"))): errs.append(f"{a.get('slug')}: prompt file missing")
    for a in agents:  # cycle check
        seen, cur = set(), a
        while cur and cur.get("reports_to") != "producer":
            if cur["slug"] in seen:
                errs.append(f"cycle at {a['slug']}"); break
            seen.add(cur["slug"]); cur = next((x for x in agents if x["slug"] == cur["reports_to"]), None)
    return errs

def mermaid(data):
    out = ["flowchart TD", '  producer["LEO: human producer"]']
    for a in data["agents"]:
        style = " (dormant)" if a["status"] == "dormant" else ""
        out.append(f'  {a["slug"]}["{a["name"]}: {a["title"]}{style}"]')
    for a in data["agents"]:
        out.append(f'  {a["reports_to"]} --> {a["slug"]}')
    return "\n".join(out)

if __name__ == "__main__":
    data = load(os.path.join(ROOT, "configs", "agents.yaml"))
    errs = validate(data)
    n = len(data["agents"]); d = sum(1 for a in data["agents"] if a["status"] == "dormant")
    if "--mermaid" in sys.argv: print(mermaid(data))
    print(f"{n} agents ({n - d} active, {d} dormant); {len(errs)} problem(s)", file=sys.stderr)
    for e in errs: print("  -", e, file=sys.stderr)
    sys.exit(1 if errs else 0)
