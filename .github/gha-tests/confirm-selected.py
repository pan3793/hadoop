# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

out = Path("confirm-evidence")
out.mkdir()
init = Path("/proc/1/comm").read_text().strip()
print("PID 1:", init, flush=True)
base = ["./mvnw", "-B", "-ntp", "--settings", ".github/maven/google-mirror-settings.xml",
        "-Pnative,!shelltest", "-Drequire.test.libhadoop", "-Drequire.openssl", "-Drequire.fuse",
        "-Drequire.snappy", "-Drequire.valgrind", "-Daether.connector.http.retryHandler.count=5"]
subprocess.run(base + ["-pl", ":hadoop-yarn-server-resourcemanager", "-am", "install", "-DskipTests"], check=True)

yarn = Path("hadoop-yarn-project/hadoop-yarn")
procfs = (yarn/"hadoop-yarn-common", "TestProcfsBasedProcessTree", 5)
token = (yarn/"hadoop-yarn-server/hadoop-yarn-server-resourcemanager", "TestDelegationTokenRenewer", 24)
summary = []
for (module, cls, expected), seed in [(procfs, 0), (procfs, 2026120902), (procfs, 2026120903), (token, 2026120902)]:
    reports = module/"target/surefire-reports"
    for old in reports.glob("TEST-*." + cls + ".xml"):
        old.unlink()
    order = ["-Djunit.jupiter.testmethod.order.default=org.junit.jupiter.api.MethodOrderer$Random",
             "-Djunit.jupiter.execution.order.random.seed=" + str(seed)] if seed else []
    rc = subprocess.run(base + ["-pl", str(module), "test", "-Dtest=" + cls, "-DreuseForks=false",
        "-Dsurefire.rerunFailingTestsCount=0", "-Djunit.jupiter.execution.parallel.enabled=false",
        "-Dmaven.test.failure.ignore=false"] + order).returncode
    (file,) = reports.glob("TEST-*." + cls + ".xml")
    suite = ET.parse(file).getroot()
    for parent in suite.iter():
        for child in list(parent):
            if child.tag in {"properties", "system-out", "system-err"}:
                parent.remove(child)
    ET.ElementTree(suite).write(out/f"{cls}-{seed}.xml", encoding="utf-8")
    cases = suite.findall("testcase")
    methods = [case.get("name") for case in cases]
    failed = [case.get("name") for case in cases if any(c.tag in {"failure", "error", "skipped",
        "flakyFailure", "flakyError", "rerunFailure", "rerunError"} for c in case)]
    ok = rc == 0 and len(cases) == expected and not failed
    if cls == token[1]:
        ok = ok and methods.index("testTokensConfExceedLimit") < methods.index("testRenewTokenUsingTokenConfProvidedByApp")
    summary.append(dict(suite=cls, seed=seed, pid1=init, ok=ok, maven_exit=rc, methods=methods, failed_or_skipped=failed))
    (out/"results.json").write_text(json.dumps(summary, indent=2) + "\n")
if not all(r["ok"] for r in summary):
    raise SystemExit(1)
