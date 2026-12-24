"""CITYWALK's two rule-based fixing phases, ported for the benchmark harness.

CITYWALK repairs a generated test file in three phases (paper section 2.6.2,
Algorithm 1 lines 9-14, Fig. 6): two rule-based passes and then one LLM round.
`bench/repair.py` is the LLM round. This module is the other two, so a method
compared against CITYWALK gets the same deterministic help CITYWALK gets.

    Phase 1  syntactic, before the first compile
        merge_includes   the focal file's #includes are merged into the test's
                         (utils.import_repair)
        remove_main      a main() the model wrote is removed when gtest is in
                         use (utils.remove_run_all)
        close_braces     unmatched `{` are closed at the end of the file
                         (evaluator.fix_unmatched_braces)
    Phase 2  compilation errors, after a failed compile
        fix_did_you_mean replace an undeclared name with the compiler's
                         suggestion, on the line it was reported
                         (utils.repair_namespace_error)
        drop_missing_includes
                         delete #includes the compiler cannot find
                         (the paper's "deleting non-existent import paths")

Ported from the authors' code (CREAM repository, `code/src`). Where a rule is
reproduced exactly, including its limits, the docstring says so; the
places it differs, each to avoid damaging a file the original would also have
damaged by accident, are marked DEVIATION.
"""

import re

INCLUDE_RE = re.compile(r'#include\s+[<"](.*?)[>"]')

# utils.import_repair: headers it never carries over from either side.
PLATFORM_HEADERS = (
    "unicode/uniset.h", "unicode/unistr.h", "unicode/utypes.h",
    "intrin.h", "immintrin.h", "ieeefp.h",
)

# utils.repair_namespace_error, verbatim. It only matches the older "error:
# undeclared identifier 'x'; did you mean" and "unknown type name" wordings; the
# current "use of undeclared identifier 'x'" does not match, which is how the
# authors' rule behaves and is kept so the comparison uses the same rule.
DID_YOU_MEAN_RE = re.compile(
    r"error:\s+(?:undeclared identifier\s?|unknown type name\s?|unknown class name\s?"
    r"|use of undeclared identifier [\w\s]+) '([\w:]+)'; did you mean '([\w:]+)'"
)
DIAGNOSTIC_RE = re.compile(r"^(.*?):(\d+):\d+: (error: .*)$", re.MULTILINE)
MISSING_INCLUDE_RE = re.compile(r"(?:fatal )?error: '([^']+)' file not found")

_STRING_RE = re.compile(r'".*?"|\'.*?\'')
_COMMENT_RE = re.compile(r"//.*|/\*.*?\*/")


def extract_includes(lines: list[str]) -> list[str]:
    """Paths of the lines that begin with #include (utils.extract_includes)."""
    found = []
    for line in lines:
        match = INCLUDE_RE.match(line)
        if match:
            found.append(match.group(1))
    return found


def merge_includes(test_source: str, focal_source: str) -> str:
    """utils.import_repair: one include block, focal file's headers first.

    The block replaces the test's first #include line and every other #include
    line is dropped; each path is rewritten as `#include <path>`. A header the
    test names that the focal file already includes (compared by file name) is
    not repeated, nor is a `.cpp`/`.cc` file or a platform header.

    DEVIATION: the original keeps the headers in a Python `set`, so their order
    changes from run to run; here the order is the focal file's, then the
    test's. A file with no #include line at all is left alone, as in the original.
    """
    test_lines = test_source.split("\n")
    focal_includes = [
        path for path in extract_includes(focal_source.split("\n"))
        if all(skip not in path for skip in PLATFORM_HEADERS)
    ]
    merged = list(dict.fromkeys(focal_includes))
    for path in extract_includes(test_lines):
        name = path.split("/")[-1]
        if name in {m.split("/")[-1] for m in merged}:
            continue
        if path.endswith(".cpp") or path.endswith(".cc"):
            continue
        if any(skip in path for skip in PLATFORM_HEADERS):
            continue
        if path not in merged:
            merged.append(path)
    out: list[str] = []
    replaced = False
    for line in test_lines:
        if INCLUDE_RE.match(line):
            if not replaced:
                out.extend(f"#include <{path}>" for path in merged)
                out.append("")
                replaced = True
        else:
            out.append(line)
    return "\n".join(out)


def remove_main(source: str) -> str:
    """utils.remove_run_all: delete a hand-written `int main(...) { ... }`.

    Applied only when the file uses gtest, which supplies its own main().

    DEVIATION: the original ends the block at the first line where the brace
    count returns to zero, which is the `int main(` line itself when the `{`
    sits on the next line, and it also drops the line before main (whatever it
    is). Here the block runs to the matching close of the first `{` at or after
    `int main(`, and nothing outside the block is removed.
    """
    if "gtest.h" not in source:
        return source
    lines = source.split("\n")
    start = next((i for i, line in enumerate(lines) if "int main(" in line), None)
    if start is None:
        return source
    depth, opened, end = 0, False, None
    for i in range(start, len(lines)):
        depth += lines[i].count("{") - lines[i].count("}")
        opened = opened or "{" in lines[i]
        if opened and depth <= 0:
            end = i
            break
    if end is None:
        return source
    return "\n".join(lines[:start] + lines[end + 1:])


def close_braces(source: str) -> str:
    """evaluator.fix_unmatched_braces: append a `}` for every unmatched `{`.

    Strings and comments are blanked first, line by line, so a brace inside
    one does not count.
    """
    close_count = open_count = 0
    for line in reversed(source.split("\n")):
        cleaned = _COMMENT_RE.sub("", _STRING_RE.sub("", line))
        for char in reversed(cleaned):
            if char == "}":
                close_count += 1
            elif char == "{":
                if close_count > 0:
                    close_count -= 1
                else:
                    open_count += 1
    if open_count:
        return source + "\n" + "}" * open_count
    return source


def phase1(test_source: str, focal_source: str) -> tuple[str, list[str]]:
    """Phase 1 on a freshly generated file. Returns (source, rules that changed it)."""
    fired = []
    for name, fix in (
        ("merge_includes", lambda s: merge_includes(s, focal_source)),
        ("remove_main", remove_main),
        ("close_braces", close_braces),
    ):
        fixed = fix(test_source)
        if fixed != test_source:
            fired.append(name)
            test_source = fixed
    return test_source, fired


def fix_did_you_mean(source: str, compiler_output: str, test_name: str) -> str:
    """utils.repair_namespace_error: take the compiler's own suggestion.

    Only diagnostics reported in the test file itself are used, and the
    replacement is made on the line the diagnostic names.
    """
    lines = source.split("\n")
    for match in DIAGNOSTIC_RE.finditer(compiler_output):
        if match.group(1).replace("\\", "/").rsplit("/", 1)[-1] != test_name:
            continue
        suggestion = DID_YOU_MEAN_RE.search(match.group(3))
        index = int(match.group(2)) - 1
        if suggestion and 0 <= index < len(lines):
            original, suggested = suggestion.groups()
            lines[index] = re.sub(rf"\b{re.escape(original)}\b", suggested, lines[index])
    return "\n".join(lines)


def drop_missing_includes(source: str, compiler_output: str) -> str:
    """Delete the #include lines whose header the compiler could not find."""
    missing = set(MISSING_INCLUDE_RE.findall(compiler_output))
    if not missing:
        return source
    return "\n".join(
        line for line in source.split("\n")
        if not (line.strip().startswith("#include") and any(path in line for path in missing))
    )


def phase2(source: str, compiler_output: str, test_name: str) -> tuple[str, list[str]]:
    """Phase 2 after a failed compile. Returns (source, rules that changed it)."""
    fired = []
    # Line-preserving fix first: the diagnostics cite line numbers of the file
    # as compiled, and deleting an #include would shift every one below it.
    for name, fix in (
        ("fix_did_you_mean", lambda s: fix_did_you_mean(s, compiler_output, test_name)),
        ("drop_missing_includes", lambda s: drop_missing_includes(s, compiler_output)),
    ):
        fixed = fix(source)
        if fixed != source:
            fired.append(name)
            source = fixed
    return source, fired
