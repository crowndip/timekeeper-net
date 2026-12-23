#!/usr/bin/env python3
"""Nightly vulnerability remediation for NuGet dependencies.

Inputs (both optional, both produced by .github/workflows/security-scan.yml):
  --dotnet-json  output of `dotnet list package --vulnerable --include-transitive --format json`
                 (one JSON document per project, concatenated)
  --osv-json     output of `osv-scanner --format json` over the packages.lock.json files

For every vulnerable (package, version) found by either source, the OSV.dev API is asked
which versions fix each advisory. The package is then pinned in Directory.Packages.props
to the lowest version that fixes *all* of its advisories (existing PackageVersion entries
are raised; transitive packages get a new entry under "Security pins", which works because
CentralPackageTransitivePinningEnabled is on).

Writes a Markdown summary to --summary and exits:
  0  nothing vulnerable, or everything vulnerable was pinned to a fix
  3  at least one advisory has no fixed version yet (needs a human / alert)
Network: api.osv.dev and api.nuget.org only.
"""
import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

PROPS = Path("Directory.Packages.props")


# ---------------------------------------------------------------- versions
def vkey(v: str):
    """Sort key for NuGet/SemVer versions: numeric core, then prerelease < release."""
    v = v.split("+", 1)[0]
    core, _, pre = v.partition("-")
    nums = [int(x) if x.isdigit() else 0 for x in core.split(".")]
    nums += [0] * (4 - len(nums))
    pre_key = (1,) if not pre else (0,) + tuple(
        (0, int(p)) if p.isdigit() else (1, p) for p in pre.split("."))
    return (tuple(nums), pre_key)


def http_json(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json",
                                                          "User-Agent": "security-scan"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


# ---------------------------------------------------------------- inputs
def iter_json_docs(text):
    dec, i = json.JSONDecoder(), 0
    while True:
        j = text.find("{", i)
        if j < 0:
            return
        try:
            obj, i = dec.raw_decode(text, j)
        except json.JSONDecodeError:
            i = j + 1
            continue
        yield obj


def from_dotnet(path):
    found = set()
    if not path or not Path(path).exists():
        return found
    for doc in iter_json_docs(Path(path).read_text()):
        for proj in doc.get("projects", []):
            for fw in proj.get("frameworks", []):
                for key in ("topLevelPackages", "transitivePackages"):
                    for p in fw.get(key, []):
                        if p.get("vulnerabilities"):
                            found.add((p["id"], p["resolvedVersion"]))
    return found


def from_osv(path):
    found = set()
    if not path or not Path(path).exists() or not Path(path).read_text().strip():
        return found
    data = json.loads(Path(path).read_text())
    for res in data.get("results", []):
        for pkg in res.get("packages", []):
            p = pkg.get("package", {})
            if p.get("ecosystem") == "NuGet" and pkg.get("vulnerabilities"):
                found.add((p["name"], p["version"]))
    return found


# ---------------------------------------------------------------- OSV fix lookup
def fixed_version_for(vuln, name, version):
    """Lowest version fixing `vuln` for `name`@`version`; None if no fix is published."""
    cur = vkey(version)
    for aff in vuln.get("affected", []):
        pkg = aff.get("package", {})
        if pkg.get("ecosystem") != "NuGet" or pkg.get("name", "").lower() != name.lower():
            continue
        for rng in aff.get("ranges", []):
            if rng.get("type") not in ("ECOSYSTEM", "SEMVER"):
                continue
            introduced, fixes = None, []
            for ev in rng.get("events", []):
                if "introduced" in ev:
                    introduced = ev["introduced"]
                elif "fixed" in ev:
                    lo = vkey("0") if introduced in (None, "0") else vkey(introduced)
                    if lo <= cur < vkey(ev["fixed"]):
                        fixes.append(ev["fixed"])
                    introduced = None
            if fixes:
                return min(fixes, key=vkey)
    return None


def nuget_versions(name):
    try:
        data = http_json(f"https://api.nuget.org/v3-flatcontainer/{name.lower()}/index.json")
        return data.get("versions", [])
    except Exception:
        return []


# ---------------------------------------------------------------- props editing
def pin(props_text, name, version, reason):
    pat = re.compile(r'(<PackageVersion\s+Include="' + re.escape(name) + r'"\s+Version=")([^"]+)(")',
                     re.IGNORECASE)
    m = pat.search(props_text)
    if m:
        if vkey(m.group(2)) >= vkey(version):
            return props_text, False
        return props_text[:m.start(2)] + version + props_text[m.end(2):], True
    anchor = '<ItemGroup Label="Security pins">'
    idx = props_text.index(anchor) + len(anchor)
    entry = (f'\n    <!-- {reason} -->'
             f'\n    <PackageVersion Include="{name}" Version="{version}" />')
    return props_text[:idx] + entry + props_text[idx:], True


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dotnet-json")
    ap.add_argument("--osv-json")
    ap.add_argument("--summary", default="security-summary.md")
    args = ap.parse_args()

    vulnerable = from_dotnet(args.dotnet_json) | from_osv(args.osv_json)
    props = PROPS.read_text()
    fixed_lines, unfixable_lines, changed = [], [], False

    for name, version in sorted(vulnerable, key=lambda t: t[0].lower()):
        res = http_json("https://api.osv.dev/v1/query",
                        {"package": {"name": name, "ecosystem": "NuGet"}, "version": version})
        vulns = res.get("vulns", [])
        if not vulns:
            continue  # reported by NuGet audit but not (yet) in OSV: re-checked next night
        targets, ids, no_fix = [], [], []
        for v in vulns:
            ids.append(v["id"])
            fv = fixed_version_for(v, name, version)
            (targets.append(fv) if fv else no_fix.append(v["id"]))
        if no_fix:
            unfixable_lines.append(f"- `{name}` {version}: no fixed version published for {', '.join(no_fix)}")
        if not targets:
            continue
        target = max(targets, key=vkey)
        available = [x for x in nuget_versions(name) if vkey(x) >= vkey(target)]
        if available:
            target = min(available, key=vkey)
        props, did = pin(props, name, target, ", ".join(sorted(ids)))
        if did:
            changed = True
            fixed_lines.append(f"- `{name}` {version} → **{target}** ({', '.join(sorted(ids))})")

    if changed:
        PROPS.write_text(props)

    out = ["## Nightly security scan", ""]
    out += ["### Pinned to fixed versions", *fixed_lines, ""] if fixed_lines else ["No fixable vulnerabilities.", ""]
    if unfixable_lines:
        out += ["### ⚠️ Vulnerable with no fix available yet", *unfixable_lines, ""]
    Path(args.summary).write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 3 if unfixable_lines else 0


if __name__ == "__main__":
    sys.exit(main())
