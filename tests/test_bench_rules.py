"""CITYWALK's two rule-based fixing phases and where the harness runs them."""

from pathlib import Path

from bench import harness, rules

FOCAL = '#include "hjson.h"\n#include <string>\n#include "intrin.h"\n\nint f() { return 1; }\n'


def test_merge_includes_puts_the_focal_headers_first_as_angle_includes():
    test = '#include <gtest/gtest.h>\n#include "hjson.h"\n#include "extra/util.h"\n\nTEST(A, B) {}\n'
    merged = rules.merge_includes(test, FOCAL)
    head = merged.split("\n\n")[0].split("\n")
    # focal's hjson.h and <string> first, intrin.h (platform header) never,
    # the test's own hjson.h not repeated, its other headers appended.
    assert head == [
        "#include <hjson.h>", "#include <string>",
        "#include <gtest/gtest.h>", "#include <extra/util.h>",
    ]
    assert "TEST(A, B) {}" in merged


def test_merge_includes_is_deterministic_and_skips_source_files():
    test = '#include <gtest/gtest.h>\n#include "impl.cpp"\n#include "other.cc"\n\nTEST(A, B) {}\n'
    first = rules.merge_includes(test, FOCAL)
    assert first == rules.merge_includes(test, FOCAL)
    assert "impl.cpp" not in first and "other.cc" not in first


def test_merge_includes_leaves_a_file_without_includes_alone():
    assert rules.merge_includes("TEST(A, B) {}\n", FOCAL) == "TEST(A, B) {}\n"


def test_remove_main_deletes_the_whole_block_even_with_the_brace_on_the_next_line():
    source = (
        '#include <gtest/gtest.h>\nTEST(A, B) { EXPECT_TRUE(true); }\n\n'
        'int main(int argc, char** argv)\n{\n  ::testing::InitGoogleTest(&argc, argv);\n'
        '  return RUN_ALL_TESTS();\n}\n'
    )
    fixed = rules.remove_main(source)
    assert "int main" not in fixed and "RUN_ALL_TESTS" not in fixed
    assert "TEST(A, B)" in fixed


def test_remove_main_only_applies_when_gtest_is_used():
    source = "#include <cassert>\nint main() {\n  assert(true);\n}\n"
    assert rules.remove_main(source) == source


def test_close_braces_ignores_braces_in_strings_and_comments():
    source = 'TEST(A, B) {\n  std::string s = "}";  // }\n  EXPECT_TRUE(true);\n'
    assert rules.close_braces(source).endswith("\n}")
    balanced = 'TEST(A, B) {\n  const char* s = "{";\n}\n'
    assert rules.close_braces(balanced) == balanced


def test_did_you_mean_uses_the_compilers_suggestion_on_the_reported_line():
    source = "line1\nauto x = Foo::Bar();\nline3\n"
    output = (
        "/tmp/t_test.cpp:2:10: error: undeclared identifier 'Bar'; did you mean 'Baz'?\n"
        "/other/file.h:2:1: error: undeclared identifier 'Bar'; did you mean 'Qux'?\n"
    )
    fixed = rules.fix_did_you_mean(source, output, "t_test.cpp")
    assert fixed.split("\n")[1] == "auto x = Foo::Baz();"   # the other file's note is ignored
    assert fixed.split("\n")[0] == "line1"


def test_did_you_mean_matches_only_the_wordings_the_authors_rule_matches():
    source = "auto x = Bar();\n"
    modern = "t_test.cpp:1:10: error: use of undeclared identifier 'Bar'; did you mean 'Baz'?\n"
    assert rules.fix_did_you_mean(source, modern, "t_test.cpp") == source
    unknown_type = "t_test.cpp:1:1: error: unknown type name 'Bar'; did you mean 'ns::Bar'?\n"
    assert rules.fix_did_you_mean("Bar b;\n", unknown_type, "t_test.cpp") == "ns::Bar b;\n"


def test_missing_includes_are_deleted():
    source = '#include <gtest/gtest.h>\n#include <gone/x.h>\nTEST(A, B) {}\n'
    output = "t.cpp:2:10: fatal error: 'gone/x.h' file not found\n"
    assert rules.drop_missing_includes(source, output) == '#include <gtest/gtest.h>\nTEST(A, B) {}\n'


def test_phase2_fixes_names_before_deleting_lines_so_line_numbers_stay_valid():
    source = '#include <gone/x.h>\nBar b;\n'
    output = (
        "t_test.cpp:1:10: fatal error: 'gone/x.h' file not found\n"
        "t_test.cpp:2:1: error: unknown type name 'Bar'; did you mean 'ns::Bar'?\n"
    )
    fixed, fired = rules.phase2(source, output, "t_test.cpp")
    assert fixed == "ns::Bar b;\n"
    assert fired == ["fix_did_you_mean", "drop_missing_includes"]


# --- where the harness applies them -------------------------------------------------

GOOD = '#include <gtest/gtest.h>\nTEST(A, ok) { EXPECT_TRUE(true); }\n'


def _fake_compiler(monkeypatch, accept):
    """Replace the compiler: `accept(text)` says whether the file would build."""
    seen = []

    def fake_run(cmd, cwd, timeout):
        path = next(Path(c) for c in cmd if str(c).endswith(".cpp"))
        text = path.read_text()
        seen.append((path.name, text))
        if accept(text):
            return harness.CommandResult("cc", 0, "", "")
        return harness.CommandResult(
            "cc", 1, "", f"{path}:1:1: fatal error: 'gone/x.h' file not found")

    monkeypatch.setattr(harness, "run", fake_run)
    monkeypatch.setattr(harness, "compile_command", lambda p, f, b, s=None: ["cc", str(f)])
    return seen


def test_phase1_runs_before_the_first_compile_and_phase2_after_the_first_failure(tmp_path, monkeypatch):
    test = tmp_path / "t_test.cpp"
    test.write_text('#include <gtest/gtest.h>\n#include <gone/x.h>\nTEST(A, ok) {\n  EXPECT_TRUE(true);\n')
    seen = _fake_compiler(monkeypatch, lambda text: "gone/x.h" not in text)
    rules_log = []
    result, source, dropped, attempts = harness._compile_with_pruning(
        None, test, tmp_path / "bin", tmp_path, cw_rules=True, rules_log=rules_log)

    assert result.ok and not dropped
    # Phase 1 closed the brace and merged includes before the first compile ...
    assert seen[0][1].rstrip().endswith("}")
    # ... the missing header failed it, phase 2 removed it, and the second compile built.
    assert [a["exit_code"] for a in attempts] == [1, 0]
    assert [e["phase"] for e in rules_log] == [1, 2]
    assert "gone/x.h" not in source


def test_without_the_rules_a_file_is_compiled_as_written(tmp_path, monkeypatch):
    test = tmp_path / "t_test.cpp"
    test.write_text(GOOD)
    seen = _fake_compiler(monkeypatch, lambda text: True)
    rules_log = []
    harness._compile_with_pruning(None, test, tmp_path / "bin", tmp_path, rules_log=rules_log)
    assert seen[0][1] == GOOD and rules_log == []


def test_phase2_does_not_use_up_a_pruning_round(tmp_path, monkeypatch):
    # Three more compiles after the rule phases must still be available.
    test = tmp_path / "t_test.cpp"
    test.write_text('#include <gtest/gtest.h>\n#include <gone/x.h>\nTEST(A, ok) { EXPECT_TRUE(true); }\n')
    seen = _fake_compiler(monkeypatch, lambda text: False)
    harness._compile_with_pruning(None, test, tmp_path / "bin", tmp_path, cw_rules=True, rules_log=[])
    # first compile, the phase-2 retry, then the pruning loop gives up because
    # the failure lies outside any case: no more than those two compiles.
    assert len(seen) == 2
