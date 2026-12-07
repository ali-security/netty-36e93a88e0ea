#!/usr/bin/env python3
"""Print a test summary and every skipped test with its reason, from the
surefire/failsafe XML reports, as the last output of the build job.

JUnit's bare "assumption is not true" message carries no cause, so for those the
reason printed is the assumption statement itself, read from the test source at
the frame the assumption failed in (e.g. `assumeTrue(OpenSsl.isTlsv13Supported())`)."""
import collections
import glob
import os
import re
import xml.etree.ElementTree as ET

FRAME = re.compile(r"at ((?:io\.netty)[\w.$]*)\.([\w$<>]+)\(([\w$]+\.java):(\d+)\)")
BARE = ("assumption is not true", "assumption is not false", "assumption was not met")

sources = collections.defaultdict(list)
for path in glob.glob("**/src/*/java/**/*.java", recursive=True):
    sources[os.path.basename(path)].append(path)


def source_statement(cls, fname, line):
    pkg_dir = "/".join(cls.split("$")[0].split(".")[:-1])
    cands = [p for p in sources.get(fname, []) if pkg_dir in p] or sources.get(fname, [])
    if not cands:
        return None
    try:
        with open(cands[0], encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return None
    i = line - 1
    if i >= len(lines):
        return None
    stmt = lines[i].strip()
    while not stmt.endswith((";", "{", ")")) and i + 1 < len(lines) and len(stmt) < 300:
        i += 1
        stmt += " " + lines[i].strip()
    return " ".join(stmt.split())


DISABLED = re.compile(r"([\w.$]+)\.(\w+)\([^)]*\)(?: throws [\w.$, ]+)? is @Disabled")


def disabled_reason(head):
    """A bare `@Disabled` gives only the method signature; read the annotation
    line (and the comment beside it, which is where netty states the cause)."""
    m = DISABLED.search(head)
    if not m:
        return None
    cls, meth = m.groups()
    fname = cls.split("$")[0].rsplit(".", 1)[-1] + ".java"
    pkg_dir = "/".join(cls.split("$")[0].split(".")[:-1])
    cands = [p for p in sources.get(fname, []) if pkg_dir in p]
    for path in cands:
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
        for i, line in enumerate(lines):
            if re.search(r"void %s\(" % re.escape(meth), line):
                for j in range(i - 1, max(i - 6, -1), -1):
                    if "@Disabled" in lines[j]:
                        return "%s (%s.%s)" % (" ".join(lines[j].split())[:150], fname[:-5], meth)
    return "@Disabled without stated cause (%s.%s)" % (fname[:-5], meth)


def reason_of(sk):
    msg = sk.get("message") or ""
    text = (sk.text or "")
    full = msg + "\n" + text
    head = " ".join(msg.split()) or " ".join(text.split())[:200] or "no reason given"
    head = re.sub(r"^org\.opentest4j\.TestAbortedException: ", "", head)
    head = re.split(r" at (?:org\.junit|java\.base|io\.netty)", head)[0]
    if "is @Disabled" in head:
        return disabled_reason(head) or head[:170]
    if any(b in head for b in BARE) or not head.strip():
        for m in FRAME.finditer(full):
            cls, _meth, fname, ln = m.groups()
            stmt = source_statement(cls, fname, int(ln))
            if stmt and "assum" in stmt.lower():
                return "%s:%s `%s`" % (fname[:-5], ln, stmt[:150])
        for m in FRAME.finditer(full):
            cls, _meth, fname, ln = m.groups()
            stmt = source_statement(cls, fname, int(ln))
            if stmt:
                return "%s (%s:%s `%s`)" % (head[:60], fname[:-5], ln, stmt[:120])
    return head[:170]


files = sorted(set(glob.glob("**/target/surefire-reports/TEST-*.xml", recursive=True)
                   + glob.glob("**/target/failsafe-reports/TEST-*.xml", recursive=True)))
total = failed = errors = skipped = 0
by_reason = collections.OrderedDict()
for f in files:
    try:
        root = ET.parse(f).getroot()
    except ET.ParseError:
        continue
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    for suite in suites:
        for case in suite.iter("testcase"):
            total += 1
            if case.find("failure") is not None:
                failed += 1
            elif case.find("error") is not None:
                errors += 1
            else:
                sk = case.find("skipped")
                if sk is not None:
                    skipped += 1
                    cls = (case.get("classname") or "").rsplit(".", 1)[-1]
                    by_reason.setdefault(reason_of(sk), []).append("%s.%s" % (cls, case.get("name")))


def render(collapse, cap):
    out = []
    for reason, tests in sorted(by_reason.items(), key=lambda kv: -len(kv[1])):
        if collapse:
            c = collections.Counter(t.split(".", 1)[0] for t in tests)
            names = ", ".join("%s(x%d)" % (k, v) if v > 1 else k for k, v in c.items())
        else:
            names = ", ".join(tests)
        if len(names) > cap:
            names = names[:cap] + " ..."
        out.append("SKIP[%d] %s -> %s" % (len(tests), reason, names))
    return out


lines = render(False, 600)
for collapse, cap in ((True, 300), (True, 120), (True, 60)):
    if sum(len(l) + 30 for l in lines) <= 15000:
        break
    lines = render(collapse, cap)
print("=" * 72)
print("Skipped tests by reason (%d skipped, %d distinct reasons; reason = JUnit message, or the"
      " failed assumption statement from the test source):" % (skipped, len(by_reason)))
for l in lines:
    print(l)
print("=" * 72)
print("TEST SUMMARY: report files=%d, tests run=%d, passed=%d, failures=%d, errors=%d, skipped=%d"
      % (len(files), total, total - failed - errors - skipped, failed, errors, skipped))
print("=" * 72)
