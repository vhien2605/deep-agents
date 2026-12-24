from bench.harness import parse_gtest_list


def test_parse_gtest_list_skips_banner_and_comments():
    text = (
        "Running main() from ./googletest/src/gtest_main.cc\n"
        "DFASearch.\n"
        "  NotOkFailedFlag\n"
        "  ContextDoesNotContainText\n"
        "Param/Suite.  # TypeParam = int\n"
        "  Case/0  # GetParam() = 3\n"
    )
    assert parse_gtest_list(text) == [
        "DFASearch.NotOkFailedFlag",
        "DFASearch.ContextDoesNotContainText",
        "Param/Suite.Case/0",
    ]


def test_parse_gtest_list_empty():
    assert parse_gtest_list("") == []
