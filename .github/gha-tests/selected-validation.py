# SPDX-License-Identifier: Apache-2.0
"""Run a bounded before/after comparison in the fork's Hadoop CI container."""
import http.server
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET

OUT = Path("selected-evidence")
MVN = [
    "./mvnw", "-B", "-ntp", "--settings", ".github/maven/google-mirror-settings.xml",
    "-Daether.connector.http.connectionMaxTtl=25",
    "-Daether.connector.http.retryHandler.count=5",
    "-Daether.connector.http.retryHandler.intervalMax=30000",
    "-Pnative", "-Drequire.test.libhadoop", "-Drequire.openssl", "-Drequire.fuse",
    "-Drequire.snappy", "-Drequire.valgrind", "-Dmaven.test.failure.ignore=false",
    "-Dsurefire.rerunFailingTestsCount=0",
]

# Each group runs in its module. Values describe the expected baseline evidence.
# "observe" accepts either outcome for an unforced race, while "trial" runs only after.
GROUPS = [
    ("hadoop-hdfs", {
        "TestViewFileSystemHdfs#testTrashRootsAfterEncryptionZoneDeletion": "test_key@0",
        "TestFileCreation#testServerDefaultsWithMinimalCaching": "WrongTypeOfReturnValue",
        "TestFileCreation#testServerDefaultsWithCaching": "WrongTypeOfReturnValue",
        "TestDFSClientRetries#testLeaseRenewAndDFSOutputStreamDeadLock": "renewLease must be stubbed on the fixture thread",
        "TestReconstructStripedFileWithValidator#testInjectedCorruptionIsDetected": "InvalidDecodingException",
        "TestReconstructStripedFileWithValidator#testValidatorWithBadDecoding": "observe",
        "TestBalancer#testHotBlockIntervalAfterStripedFailure": "/system/balancer.id",
        "TestReplaceDatanodeFailureReplication#testWithOnlyLastDatanodeIsAlive": "the last pipeline member must survive",
        "TestDataNodeErasureCodingMetrics#testReconstructionBytesPartialGroup2": "ecReconstructionBytesRead",
        "TestDataNodeErasureCodingMetrics#testReconstructionBytesPartialGroup3": "ecReconstructionBytesRead",
        "TestIncrementalBlockReports#testIBRRaceCondition": "Expected captured incremental block reports",
        "TestIncrementalBlockReports#testIBRRaceCondition2": "trial",
        "TestIncrementalBlockReports#testIBRRaceCondition3": "trial",
        "TestDirectoryScanner#testThrottleAfterSlowDirectoryRead": "Throttle is too permissive",
    }),
    ("hadoop-hdfs-rbf", {"TestRouterAsyncRpcClient#testInvokeSingle": "must record a processing sample"}),
    ("hadoop-hdfs-httpfs", {
        "TestHttpFSWithHttpFSFileSystem#testStatusAcrossStorageUpdate": "460522",
        "TestHttpFSServer#testStatusWireFields": "pass",
    }),
    ("hadoop-yarn-common", {
        "TestWebApp#testCreateWithNonZeroPort": "Address already in use",
        "TestWebApp#testCreateWithBindAddressNonZeroPort": "Address already in use",
    }),
    ("hadoop-yarn-server-common", {
        "TestPriorityRouterPolicy#testUpdateReservation": "No Active Subcluster with weight vector",
        "TestFederationSQLServerScriptAccuracy#checkSqlServerScriptAccuracy": "Expected each SQL Server table definition",
    }),
    ("hadoop-yarn-server-nodemanager", {
        "TestFederationInterceptor#testRecoverWithAMRMProxyHA": "expected: <1> but was: <0>",
        "TestLogAggregationService#testLocalFileDeletionAfterUpload": "trial",
    }),
    ("hadoop-yarn-server-router", {
        "TestRouterWebServicesREST#testUpdateAppPriorityXML": "expected: <200> but was: <503>",
    }),
    ("hadoop-sls", {"TestAMSimulator#testMetricsCsvStopsWithScheduler": "CSV reporter recreated its output"}),
    ("hadoop-aws", {"TestIAMInstanceCredentialsProvider#testIAMInstanceCredentialsInstantiate": "Cause not a IOException"}),
    ("hadoop-yarn-server-resourcemanager", {"TestMetricsInvariantChecker": "JavaScript engine not available"}),
    ("hadoop-sls", {
        "TestSLSRunner": "Scripted SLS invariants require a JavaScript engine",
        "TestSLSDagAMSimulator": "Scripted SLS invariants require a JavaScript engine",
        "TestSLSGenericSynth": "Scripted SLS invariants require a JavaScript engine",
        "TestSLSStreamAMSynth": "Scripted SLS invariants require a JavaScript engine",
    }),
    ("hadoop-sls", {"TestReservationSystemInvariants": "Configured invariant checker never completed|Scheduled invariant failed"}),
    ("hadoop-hdfs", {
        "TestDFSUtil": "trial", "TestWebHdfsTimeouts": "trial",
        "TestFsVolumeList#testInstanceOfAddReplicaThreadPool": "trial",
        "TestBalancerRPCDelay": "trial",
        "TestBalancerWithHANameNodes#testBalancerWithObserverWithFailedNode": "trial",
    }),
    ("hadoop-mapreduce-client-jobclient", {
        "TestMROldApiJobs#testJobSucceed": "trial", "TestPipeApplication": "trial",
        "TestMRJobsWithProfiler#testDifferentProfilers": "trial",
    }),
    ("hadoop-streaming", {"TestFileArgs": "trial"}),
    ("hadoop-yarn-server-timelineservice-documentstore", {
        "TestDocumentStoreTimelineWriterImpl": "trial", "TestDocumentStoreCollectionCreator": "trial",
        "TestCosmosDBDocumentStoreReader": "trial", "TestCosmosDBDocumentStoreWriter": "trial",
        "TestDocumentStoreTimelineReaderImpl": "trial",
    }),
]
MODULE_NAMES = sorted({module for module, group in GROUPS})


STOCK = {"TestSLSRunner", "TestSLSDagAMSimulator", "TestSLSGenericSynth", "TestSLSStreamAMSynth",
         "TestReservationSystemInvariants", "TestMetricsInvariantChecker"}


FIXED_COUNTS = {"TestSLSRunner": 22, "TestSLSDagAMSimulator": 3, "TestSLSGenericSynth": 3,
                "TestSLSStreamAMSynth": 3, "TestReservationSystemInvariants": 2,
                "TestMetricsInvariantChecker": 2}


def active_specs(group, phase):
    if phase == "stock":
        return {k: "zero" if k in STOCK else "pass" for k in group
                if k in STOCK or k == "TestHttpFSWithHttpFSFileSystem#testStatusAcrossStorageUpdate"}
    return {k: v for k, v in group.items() if phase == "after" or v != "trial"}


def paths():
    files = subprocess.check_output(["git", "ls-files", "*/pom.xml"], text=True)
    modules = {p.parent.name: p.parent for p in map(Path, files.splitlines())
               if p.parent.name in MODULE_NAMES}
    assert set(modules) == set(MODULE_NAMES), set(MODULE_NAMES) - set(modules)
    return modules


class Metadata(http.server.BaseHTTPRequestHandler):
    def reply(self):
        self.send_response(400)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_PUT = reply

    def log_message(self, *args):
        pass


def test_selector(specs):
    classes = {}
    for spec in specs:
        name, _, method = spec.partition("#")
        classes.setdefault(name, [])
        if method:
            classes[name].append(method)
    return ",".join(name + ("#" + "+".join(methods) if methods else "")
                    for name, methods in classes.items())


def collect(folder, specs, phase):
    suites = {}
    for xml in folder.glob("TEST-*.xml"):
        suite = ET.parse(xml).getroot()
        suites[suite.get("name").rsplit(".", 1)[-1]] = suite
    results = []
    for spec, before in specs.items():
        name, _, method = spec.partition("#")
        want = "pass" if phase == "after" else before
        suite = suites.get(name)
        cases = [] if suite is None else [
            case for case in suite.iter("testcase")
            if not method or re.split(r"[\s(\[]", case.get("name"), 1)[0] == method
        ]
        executed = [case for case in cases if case.find("skipped") is None]
        failures = [entry for case in executed for entry in case
                    if entry.tag in ("failure", "error", "flakyFailure", "flakyError")]
        errors = [dict(type=f.get("type", ""), message=f.get("message", "")[:1300],
                       trace=(f.text or "")[:3500]) for f in failures]
        if want == "zero":
            # A missing suite can also mean a broken selector. Require its XML.
            ok = suite is not None and not executed
        elif want in ("pass", "observe"):
            ok = bool(executed) and (not errors or want == "observe")
        else:
            ok = bool(errors) and all(any(sig in json.dumps(err) for sig in want.split("|"))
                                      for err in errors)
        if phase == "after" and spec in FIXED_COUNTS:
            ok = ok and len(executed) == FIXED_COUNTS[spec]
        results.append(dict(test=spec, expectation=want, executed=len(executed),
                            skipped=len(cases) - len(executed), failures=len(errors),
                            suite_present=suite is not None, diagnostics=errors, ok=ok))
    return results


def run_tests(phase):
    modules = paths()
    results = []
    evidence = OUT / (phase + ".json")
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Metadata) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for seq, (module, group) in enumerate(GROUPS):
            specs = active_specs(group, phase)
            if not specs:
                continue
            folder = modules[module] / "target/surefire-reports"
            for xml in folder.glob("TEST-*.xml"):
                xml.unlink()
            if module == "hadoop-yarn-server-common":
                sql = modules[module] / "target/test-classes/SQLServer/FederationStateStoreTables.sql"
                sql.unlink(missing_ok=True)
            env = os.environ.copy()
            args = ["-pl", ":" + module, "test", "-Dtest=" + test_selector(specs)]
            if "TestReservationSystemInvariants" in specs:
                args.append("-DwithoutInvariantEngine")
            if module == "hadoop-aws":
                env.update(AWS_EC2_METADATA_SERVICE_ENDPOINT=f"http://127.0.0.1:{server.server_port}",
                           AWS_EC2_METADATA_DISABLED="true" if phase == "after" else "false")
            label = f"{phase}-{seq:02}-{module}"
            print(f"::group::{label} {test_selector(specs)}", flush=True)
            log = OUT / (label + ".log")
            with log.open("w") as dest:
                run = subprocess.run(MVN + args, env=env, stdout=dest, stderr=subprocess.STDOUT)
            with log.open("rb") as dest:
                dest.seek(max(0, log.stat().st_size - 20000))
                tail = dest.read().decode(errors="replace")
            print(tail[-4500:], flush=True)
            log.write_text(tail)
            rows = collect(folder, specs, phase)
            # A non-test failure must never count as successful evidence.
            if run.returncode and (not any(row["failures"] for row in rows)
                                   or "There are test failures" not in tail):
                rows.append(dict(test=module + " Maven lifecycle", expectation="success",
                                 executed=0, skipped=0, failures=1, diagnostics=[],
                                 suite_present=False, ok=False))
            results.extend(rows)
            evidence.write_text(json.dumps(results, indent=2))
            for row in rows:
                print(row["test"], row["executed"], "executed,", row["failures"], "failed",
                      "as expected" if row["ok"] else "(unexpected)")
            print("::endgroup::", flush=True)
        server.shutdown()


def build(phase):
    names = MODULE_NAMES
    if phase == "after":
        changed = subprocess.check_output(["git", "diff", "--name-only", "HEAD^", "HEAD"], text=True).splitlines()
        names = [name for name, folder in paths().items()
                 if any(file.startswith(folder.as_posix() + "/") for file in changed)]
    args = ["-pl", ",".join(":" + m for m in names)]
    if phase == "before":
        args.append("-am")
    subprocess.run(MVN + args + ["install", "-DskipTests"], check=True)


def check():
    good = True
    lines = ["| Phase | Selector | Executed | Failed | Meets expectation |",
             "| --- | --- | ---: | ---: | --- |"]
    for phase in ("stock", "before", "after"):
        path = OUT / (phase + ".json")
        results = json.loads(path.read_text()) if path.exists() else []
        expected = {test for _, group in GROUPS for test in active_specs(group, phase)}
        missing = expected - {r["test"] for r in results}
        for test in sorted(missing):
            lines.append(f"| {phase} | {test} | | | missing |")
        good = good and not missing
        for r in results:
            lines.append("| {} | {} | {} | {} | {} |".format(
                phase, r["test"], r["executed"], r["failures"], "yes" if r["ok"] else "**no**"))
            good = good and r["ok"]
    summary = "\n".join(lines) + "\n"
    (OUT / "summary.md").write_text(summary)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            stream.write(summary)
    print(summary)
    return 0 if good else 1


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    if sys.argv[1] == "check":
        sys.exit(check())
    {"build": build, "test": run_tests}[sys.argv[1]](sys.argv[2])
