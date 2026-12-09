# SPDX-License-Identifier: Apache-2.0
"""Collect first-attempt evidence from selected excluded Java suites."""
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

OUT = Path("repeat-evidence")
MAVEN = [
    "./mvnw", "-B", "-ntp", "--settings", ".github/maven/google-mirror-settings.xml",
    "-Daether.connector.http.connectionMaxTtl=25", "-Daether.connector.http.retryHandler.count=5",
    "-Daether.connector.http.retryHandler.intervalMax=30000", "-Pnative,!shelltest",
    "-Drequire.test.libhadoop", "-Drequire.openssl", "-Drequire.fuse", "-Drequire.snappy",
    "-Drequire.valgrind", "-Dsurefire.rerunFailingTestsCount=0",
]
ROUNDS = ["round1", "round2", "round3"]
PHASES = ROUNDS + ["probe", "fixed"]
FULL = {
    "hadoop-hdfs": ["TestBalancer", "TestCacheDirectives", "TestObserverReadProxyProvider",
                    "TestBlockReportLease", "TestWebHdfsDataLocality"],
    "hadoop-yarn-common": ["TestProcfsBasedProcessTree"],
    "hadoop-yarn-server-nodemanager": ["TestFederationInterceptor"],
    "hadoop-yarn-server-router": ["TestFederationInterceptorREST"],
    "hadoop-yarn-server-resourcemanager": ["TestCapacityOverTimePolicy", "TestContinuousScheduling",
                                          "TestDelegationTokenRenewer"],
    "hadoop-mapreduce-client-jobclient": ["TestMiniMRClientCluster", "TestMRAMWithNonNormalizedCapabilities"],
}
FOCUSED = {"TestBalancer": "testBalancerWithStripedFile+testBalancerWithIncludeList",
           "TestCacheDirectives": "testReplicationFactor"}
# Each controlled probe must fail for its specified reason before the repair.
PROBES = {
    "hadoop-hdfs": {"TestCacheDirectives#testLastEmptyReport": "NameNode still advertises the evicted replica"},
    "hadoop-yarn-server-nodemanager": {"TestFederationInterceptor#testSubClusterTimeOut": "expected: <2> but was: <0>"},
}
FIXED = {
    "hadoop-hdfs": ["TestCacheDirectives#testLastEmptyReport+testReplicationFactor"],
    "hadoop-yarn-server-nodemanager": ["TestFederationInterceptor"],
}


def selections(phase):
    if phase == "probe":
        return {m: list(tests) for m, tests in PROBES.items()}
    if phase == "fixed":
        return FIXED
    return {m: [s + "#" + FOCUSED[s] if phase != "round1" and s in FOCUSED else s for s in tests]
            for m, tests in FULL.items()}


def read_suite(folder, spec, expected):
    name, _, methods = spec.partition("#")
    matches = list(folder.glob("TEST-*." + name + ".xml"))
    rows = []
    errors = []
    if len(matches) != 1:
        errors.append(f"{len(matches)} suite reports")
    else:
        root = ET.parse(matches[0]).getroot()
        totals = [int(root.get(k, "0")) for k in ("tests", "errors", "failures", "skipped")]
        for case in root.iter("testcase"):
            failed = [el for el in case if el.tag in ("error", "failure", "rerunFailure",
                                                       "rerunError", "flakyFailure", "flakyError")]
            rows.append({"name": case.get("name"), "seconds": case.get("time"),
                         "skipped": case.find("skipped") is not None,
                         "errors": [{"type": el.get("type"), "message": el.get("message", "")[:1600],
                                     "stack": (el.text or "")[:3500]} for el in failed]})
        if totals[0] != len(rows) or totals[3] != sum(r["skipped"] for r in rows):
            errors.append("Surefire counts disagree with test cases")
        if sum(totals[1:3]) != sum(bool(r["errors"]) for r in rows):
            errors.append("Surefire failure count disagrees with test cases")
    executed = [r for r in rows if not r["skipped"]]
    if not executed:
        errors.append("zero executed tests")
    for method in methods.split("+") if methods else []:
        if not any(r["name"].split("(")[0].split("[")[0] == method for r in executed):
            errors.append("missing method " + method)
    failed = [r for r in executed if r["errors"]]
    if expected:
        if not failed or not all(expected in json.dumps(r["errors"]) for r in failed):
            errors.append("missing expected diagnostic: " + expected)
    elif failed:
        errors.append(f"{len(failed)} failed tests")
    return dict(selector=spec, executed=len(executed), skipped=len(rows) - len(executed),
                failures=len(failed), problems=errors, cases=rows)


def test(phase):
    files = subprocess.check_output(["git", "ls-files", "*/pom.xml"], text=True).splitlines()
    modules = {p.parent.name: p.parent for p in map(Path, files)}
    for mod, specs in selections(phase).items():
        key = phase + "-" + mod
        reports = modules[mod] / "target/surefire-reports"
        for old in reports.glob("TEST-*.xml"):
            old.unlink()
        args = ["-pl", ":" + mod, "test", "-Dtest=" + ",".join(specs),
                "-Djunit.jupiter.execution.parallel.enabled=false", "-DreuseForks=false",
                "-Dmaven.test.failure.ignore=true"]
        if phase in ("round2", "round3"):
            args += ["-Djunit.jupiter.testmethod.order.default=org.junit.jupiter.api.MethodOrderer$Random",
                     "-Djunit.jupiter.execution.order.random.seed=202612090" + phase[-1]]
        print("::group::" + key + " " + ",".join(specs), flush=True)
        log = OUT / (key + ".log")
        with log.open("w") as dest:
            proc = subprocess.run(MAVEN + args, stdout=dest, stderr=subprocess.STDOUT)
        with log.open("rb") as src:
            src.seek(max(0, log.stat().st_size - 65536))
            tail = src.read().decode(errors="replace")
        log.write_text(tail)
        print(tail[-2800:], flush=True)
        suites = [read_suite(reports, spec, PROBES.get(mod, {}).get(spec) if phase == "probe" else None)
                  for spec in specs]
        (OUT / (key + ".json")).write_text(json.dumps(dict(module=mod, phase=phase,
                                                          maven_exit=proc.returncode, suites=suites), indent=2))
        for suite in suites:
            print(suite["selector"], suite["executed"], "executed", suite["failures"], "failed",
                  suite["problems"], flush=True)
        print("::endgroup::", flush=True)


def check():
    rows = ["| Phase | Selector | Executed | Skipped | Failed | Result |", "|---|---|---:|---:|---:|---|"]
    good = True
    for phase in PHASES:
        for mod, specs in selections(phase).items():
            result = OUT / f"{phase}-{mod}.json"
            run = json.loads(result.read_text()) if result.exists() else {}
            if run.get("maven_exit") != 0:
                rows.append(f"| {phase} | {mod} lifecycle | | | | missing or failed |")
                good = False
            seen = set()
            for suite in run.get("suites", []):
                seen.add(suite["selector"])
                good = good and not suite["problems"]
                result_text = ", ".join(suite["problems"]) or ("expected failure" if phase == "probe" else "passed")
                rows.append("| {} | {} | {} | {} | {} | {} |".format(phase, suite["selector"], suite["executed"],
                             suite["skipped"], suite["failures"], result_text))
            if seen != set(specs):
                good = False
    summary = "\n".join(rows) + "\n"
    (OUT / "summary.md").write_text(summary)
    print(summary)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as dest:
            dest.write(summary)
    return 0 if good else 1


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    command = sys.argv[1]
    if command == "build":
        subprocess.run(MAVEN + ["-pl", ",".join(":" + mod for mod in FULL), "-am", "install", "-DskipTests"],
                       check=True)
    elif command in PHASES:
        test(command)
    elif command == "check":
        sys.exit(check())
    else:
        raise ValueError(command)
