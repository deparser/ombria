"""Tests for the text of the sandbox profile and its write filters (pure strings, no ``sandbox-exec`` needed)."""

import re

import pytest

from ombria.execution.sandbox import TEMP_DIR_NAME, build_profile, glob_filter, literal_filter, xcrun_cache_filter


def workdir_regex_writes(profile):
    """
    List the regex write rules of a profile, leaving out the cache of xcrun, which is outside the working folder.

    :param profile: the profile text
    :return: the lines that allow writes by regex
    """
    # the xcrun cache is the only regex rule that every profile has
    return [line for line in profile.splitlines() if "file-write* (regex" in line and "xcrun_db" not in line]


def test_profile_allows_the_whole_workdir_without_filters(tmp_path):
    """Without ``write_allow`` the working directory is writable as a whole and there are no regex rules."""
    profile = build_profile(tmp_path, [])
    assert f'(allow file-write* (subpath "{tmp_path.resolve()}"))' in profile
    assert not workdir_regex_writes(profile)


def test_profile_with_filters_allows_only_them(tmp_path):
    """With ``write_allow`` the whole workdir is not writable, only the filters and the private temporary folder."""
    # one default-style filter and one anchored folder filter
    filters = [glob_filter(tmp_path, "*.csv"), glob_filter(tmp_path, "exports/**", anchored=True)]
    profile = build_profile(tmp_path, [tmp_path / ".env"], filters)

    # the working folder as a whole is not allowed any more, the temporary folder and the filters are
    assert f'(allow file-write* (subpath "{tmp_path.resolve()}"))' not in profile
    assert f'(allow file-write* (subpath "{tmp_path.resolve() / TEMP_DIR_NAME}"))' in profile
    assert profile.count("(allow file-write* (regex") == 2

    # the denials of the secret paths still come after every allowance
    assert profile.rindex("(allow file-write*") < profile.index("(deny file-read* file-read-data")


def test_empty_filters_allow_nothing_but_the_temporary_folder(tmp_path):
    """An empty list is a restriction, not the absence of one."""
    profile = build_profile(tmp_path, [], [])
    assert not workdir_regex_writes(profile) and TEMP_DIR_NAME in profile


def test_floating_glob_matches_extension_at_any_depth_ignoring_case(tmp_path):
    """``*.csv`` becomes a regex that matches data files in the root and in subfolders, in any case."""
    # the filter is a regex literal; the profile string has no backslash to get wrong
    text = glob_filter(tmp_path, "*.csv")
    assert text.startswith('(regex #"^') and "\\" not in text
    regex = re.compile(text[len('(regex #"') : -2])
    base = str(tmp_path.resolve())

    # data files match, other files do not
    assert regex.match(f"{base}/out.csv") and regex.match(f"{base}/a/b/OUT.CSV")
    assert not regex.match(f"{base}/result.txt") and not regex.match(f"{base}/out.csv.txt")
    assert not regex.match(f"{base}x/out.csv") and not regex.match("/elsewhere/out.csv")


def test_anchored_glob_covers_the_folder_below_it(tmp_path):
    """An anchored folder glob covers its content but not a folder of the same name deeper down."""
    regex = re.compile(glob_filter(tmp_path, "exports/", anchored=True)[len('(regex #"') : -2])
    base = str(tmp_path.resolve())
    assert regex.match(f"{base}/exports/a.txt") and regex.match(f"{base}/exports/x/y.txt")
    assert not regex.match(f"{base}/other/exports/a.txt") and not regex.match(f"{base}/exports2/a.txt")


def test_special_characters_are_matched_literally(tmp_path):
    """A dot or a plus in a glob or in the folder name is not a regex operator."""
    regex = re.compile(glob_filter(tmp_path, "data.v1+.csv", anchored=True)[len('(regex #"') : -2])
    base = str(tmp_path.resolve())
    assert regex.match(f"{base}/data.v1+.csv") and not regex.match(f"{base}/dataxv1+.csv")


@pytest.mark.parametrize("glob", ["[ab].csv", 'we"ird.csv', "back\\slash.csv"])
def test_unsupported_globs_give_no_filter(tmp_path, glob):
    """A glob that cannot be written safely is dropped, which only makes the restriction stricter."""
    assert glob_filter(tmp_path, glob) is None


def test_write_deny_filters_come_after_every_allowance(tmp_path):
    """A denied filter wins over the allow filter that also matches the file, because it is written later."""
    # a data filter and a denial of one data file and of the secret-looking names
    secret_csv = tmp_path / "keep.csv"
    allow = [glob_filter(tmp_path, "*.csv")]
    profile = build_profile(tmp_path, [], allow, [literal_filter(secret_csv), glob_filter(tmp_path, "*secret*")])

    # the denials are written, and they follow the last allowance
    assert f'(deny file-write* (literal "{secret_csv.resolve()}"))' in profile
    assert profile.count("(deny file-write* (regex") == 1
    assert profile.rindex("(allow file-write*") < profile.index("(deny file-write* (literal")


def test_secret_name_filter_matches_new_data_files_at_any_depth(tmp_path):
    """The filter for ``*secret*`` covers ``secrets.csv`` in the root and in subfolders, in any case."""
    # the regex starts at the working folder and floats
    regex = re.search(r'regex #"(.*)"', glob_filter(tmp_path, "*secret*")).group(1)
    assert regex.startswith(f"^{tmp_path.resolve()}/(.*/)?")
    assert "[sS][eE][cC][rR][eE][tT]" in regex


@pytest.mark.parametrize("folder", ["/", "/Users", "~", "~/Library", "/private/tmp"])
def test_folders_that_hold_the_user_folder_cannot_be_a_project(folder):
    """The code may read and write the whole project: in these it could change ``~/.zshrc`` or add a launch agent."""
    from pathlib import Path

    from ombria.execution.sandbox import UnsafeWorkdirError, check_workdir

    with pytest.raises(UnsafeWorkdirError, match="too broad"):
        check_workdir(Path(folder).expanduser())


def test_a_project_inside_the_home_folder_is_accepted(tmp_path):
    """A folder below the home folder, or anywhere else, is a normal project; it need not exist to be checked."""
    from pathlib import Path

    from ombria.execution.sandbox import check_workdir

    check_workdir(Path.home() / "Documents" / "a-project")
    check_workdir(Path.home() / "Library" / "Mobile Documents" / "a-project")
    check_workdir(tmp_path)


def test_the_sandbox_refuses_to_run_in_the_home_folder_and_leaves_nothing_there(monkeypatch):
    """Whatever calls it, the runner checks the folder before it creates its temporary folder in it."""
    from pathlib import Path

    from ombria.execution import sandbox

    monkeypatch.setattr(sandbox.os, "access", lambda *args: True)
    with pytest.raises(sandbox.UnsafeWorkdirError):
        sandbox.run_shell("true", Path.home())
    assert not (Path.home() / sandbox.TEMP_DIR_NAME).exists()


def test_only_the_xcrun_cache_of_the_user_temporary_folder_is_opened(tmp_path, monkeypatch):
    """The cache files of xcrun match the filter; any other file of that folder does not."""
    # a fictional temporary folder of the user
    monkeypatch.setattr("ombria.execution.sandbox.os.confstr", lambda name: str(tmp_path) + "/")
    cache = xcrun_cache_filter()
    pattern = re.search(r'#"(.*)"', cache).group(1)
    base = str(tmp_path.resolve())

    # the cache and its temporary copies match, nothing else does
    assert re.match(pattern, f"{base}/xcrun_db") and re.match(pattern, f"{base}/xcrun_db-e2CGffTG")
    for other in ("other.txt", "xcrun_db-x/inner", "xcrun_db.bak", "sub/xcrun_db"):
        assert not re.match(pattern, f"{base}/{other}")

    # the profile opens it after the denial of the private folders
    profile = build_profile(tmp_path, [])
    assert profile.index(cache) > profile.index(
        '(deny file-read-data file-read-xattr (subpath "/private/var/folders"))'
    )


def test_no_xcrun_cache_filter_without_a_temporary_folder(monkeypatch):
    """A system that does not know the folder gets no allowance."""

    def refuse(name):
        raise ValueError("unrecognized configuration name")

    monkeypatch.setattr("ombria.execution.sandbox.os.confstr", refuse)
    assert xcrun_cache_filter() is None
