from pathlib import Path

from omf.runtime.datasets.loader import _match_file


def test_match_file_prefers_specific_token_over_common_app_token(tmp_path: Path):
    # Many files share the common CARDDEMO token; TRANSACT is the discriminating token.
    files = [
        tmp_path / "AWS.M2.CARDDEMO.ACCTDATA.PS",
        tmp_path / "AWS.M2.CARDDEMO.CUSTDATA.PS",
        tmp_path / "AWS.M2.CARDDEMO.CARDDATA.PS",
        tmp_path / "transact.txt",
    ]
    for f in files:
        f.write_text("x\n", encoding="utf-8")

    match = _match_file("AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS", files)
    assert match is not None
    assert match.name == "transact.txt"


def test_match_file_keeps_true_ambiguity_unresolved(tmp_path: Path):
    files = [tmp_path / "TRANFILEA.txt", tmp_path / "TRANFILEB.txt"]
    for f in files:
        f.write_text("x\n", encoding="utf-8")

    match = _match_file("AWS.M2.CARDDEMO.TRANFILE.VSAM.KSDS", files)
    assert match is None


def test_match_file_prefers_ascii_path_for_ascii_profile(tmp_path: Path):
    files = [
        tmp_path / "data" / "EBCDIC" / "AWS.M2.CARDDEMO.CARDDATA.PS",
        tmp_path / "data" / "ASCII" / "carddata.txt",
    ]
    for f in files:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x\n", encoding="utf-8")

    match = _match_file("AWS.M2.CARDDEMO.CARDDATA.VSAM.KSDS", files, encoding_profile="ascii")
    assert match is not None
    assert "ASCII" in str(match)


def test_match_file_prefers_ebcdic_path_for_ebcdic_profile(tmp_path: Path):
    files = [
        tmp_path / "data" / "EBCDIC" / "AWS.M2.CARDDEMO.CARDDATA.PS",
        tmp_path / "data" / "ASCII" / "carddata.txt",
    ]
    for f in files:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x\n", encoding="utf-8")

    match = _match_file("AWS.M2.CARDDEMO.CARDDATA.VSAM.KSDS", files, encoding_profile="ebcdic")
    assert match is not None
    assert "EBCDIC" in str(match)
