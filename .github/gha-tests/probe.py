# Licensed to the Apache Software Foundation (ASF) under the Apache License 2.0.
import sys, glob, xml.etree.ElementTree as ET
bad = n = 0
for f in glob.glob('**/target/surefire-reports/TEST-*.xml', recursive=True):
    r = ET.parse(f).getroot()
    c = list(r.iter('testcase')); n += len(c)
    sk = sum(x.find('skipped') is not None for x in c)
    print(f"PROBE round={sys.argv[1]} {r.get('name')} tests={len(c)} skipped={sk} time={r.get('time')}")
    for x in c:
        for e in list(x.findall('failure')) + list(x.findall('error')):
            bad += 1
            print(f"PROBE round={sys.argv[1]} FAIL {x.get('classname')}#{x.get('name')}: {(e.get('message') or e.get('type') or '')[:300]!r}")
print(f"PROBE round={sys.argv[1]} total={n} bad={bad}")
sys.exit(1 if bad or not n else 0)
