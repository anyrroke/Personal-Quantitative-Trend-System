"""IB Gateway checks for this Mac (Phase 3C-R3 A.2, 2026-12-13). READ-ONLY.

    uv run python scripts/ibgateway/check.py preinstall
    uv run python scripts/ibgateway/check.py postinstall [--dmg PATH_TO_DOWNLOADED_DMG]

preinstall: macOS / CPU / disk, existing IB Gateway or TWS installs and processes, API ports,
  and the CURRENT official Stable build from Interactive Brokers' own download server
  (version.json + HTTP HEAD of the matching installer: size, Last-Modified). Nothing is
  downloaded or installed.
postinstall: the runtime's gateway diagnosis (installed / running / port / paper-live by port)
  and, if you give the dmg you downloaded yourself, its SHA-256 plus Apple's signature checks
  (`spctl --assess`, `codesign`-style output via spctl). The dmg is never mounted or opened.

Never: download, install, start, log in, change IBKR settings or read credentials."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

BASE = "https://download2.interactivebrokers.com/installers/ibgateway"
PAGE = "https://www.interactivebrokers.com/en/trading/ibgateway-stable.php"


def installer_name(channel: str, arch: str) -> str:
    return f"ibgateway-{channel}-standalone-{'macos-arm' if arch == 'arm64' else 'macosx-x64'}.dmg"


def official_version(channel: str) -> dict[str, str]:
    with urllib.request.urlopen(f"{BASE}/{channel}-standalone/version.json", timeout=15) as r:
        text = r.read().decode()
    m = re.search(r"\((\{.*\})\)", text)
    return json.loads(m.group(1)) if m else {"raw": text[:200]}


def head(url: str) -> dict[str, str]:
    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req, timeout=15) as r:
        return {"status": str(r.status), "bytes": r.headers.get("Content-Length", ""),
                "last_modified": r.headers.get("Last-Modified", "")}  # fmt: skip


def preinstall() -> int:
    from pqp.runtime import ibgateway as gw

    arch = platform.machine()
    print(f"macOS {platform.mac_ver()[0]} / {arch}")
    print(f"free disk: {shutil.disk_usage(Path.home()).free / 2**30:.0f} GiB")
    installs = gw.find_installs()
    print(f"existing installs: {[str(p) for p in installs] or 'none'}")
    print(f"running: {gw.running_process(gw.ps_lines()) or 'no IB Gateway / TWS process'}")
    for port in (4001, 4002, 7496, 7497):
        print(f"port {port}: {'open' if gw.port_open('127.0.0.1', port, 0.5) else 'closed'}")
    for channel in ("stable", "latest"):
        v = official_version(channel)
        url = f"{BASE}/{channel}-standalone/{installer_name(channel, arch)}"
        print(f"official {channel}: {v.get('buildVersion')} built {v.get('buildDateTime')}")
        print(f"  installer for this Mac: {url}")
        print(f"  HEAD: {head(url)}")
    print(f"official download page: {PAGE}")
    print("NOT downloaded, NOT installed: both need your approval (see the install guide).")
    return 0


def postinstall(dmg: str | None) -> int:
    from pqp.core.config import Settings
    from pqp.runtime import ibgateway as gw

    s = Settings()
    probe = gw.diagnose(s.ib_host, s.ib_port, s.ib_client_id)
    for k, v in probe.as_dict().items():
        print(f"{k}: {v}")
    if dmg:
        p = Path(dmg)
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        print(f"dmg: {p.name} bytes={p.stat().st_size} sha256={digest}")
        for cmd in (["spctl", "--assess", "--type", "open", "--context",
                     "context:primary-signature", "-vv", str(p)],
                    ["codesign", "--verify", "--verbose=2", str(p)]):  # fmt: skip
            r = subprocess.run(cmd, capture_output=True, text=True, check=False)
            print(f"$ {' '.join(cmd[:-1])} <dmg> -> rc={r.returncode}")
            print("  " + (r.stdout + r.stderr).strip().replace("\n", "\n  "))
    return 0 if probe.state == gw.REACHABLE else 3


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mode", choices=("preinstall", "postinstall"))
    ap.add_argument("--dmg", default=None)
    a = ap.parse_args()
    return preinstall() if a.mode == "preinstall" else postinstall(a.dmg)


if __name__ == "__main__":
    raise SystemExit(main())
