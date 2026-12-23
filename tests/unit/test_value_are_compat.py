from omf.compiler.engine import BuildEngine


def test_value_are_same_line_is_blanked_preserving_columns():
    src = (
        "018100     05 WS-TEST-DOCT              PIC X(04).\n"
        "018200        88 VALID-DOCTYP           VALUE ARE\n"
        "018300           'APPI' 'CORR'.\n"
    )
    out = BuildEngine._fix_value_are(src)
    lines = out.splitlines()
    assert "ARE" not in lines[1]
    assert "VALUE" in lines[1]
    assert len(lines[1]) == len(src.splitlines()[1])
    assert lines[2] == src.splitlines()[2]


def test_value_are_on_next_line_and_comments_untouched():
    src = (
        "000100        88 VALID-X  VALUE\n"
        "000200           ARE 'A' 'B'.\n"
        "000300* NOTE: VALUE ARE IN A COMMENT STAYS\n"
        "000400     FD IN-FILE LABEL RECORDS ARE STANDARD.\n"
    )
    out = BuildEngine._fix_value_are(src).splitlines()
    assert out[1][7:].strip() == "'A' 'B'."
    assert out[2] == "000300* NOTE: VALUE ARE IN A COMMENT STAYS"
    assert "LABEL RECORDS ARE STANDARD" in out[3]


def test_values_are_left_alone():
    src = "000100        88 OK  VALUES ARE 'A' 'B'.\n"
    assert BuildEngine._fix_value_are(src) == src


def _fixed(*area_lines):
    return "\n".join("       " + l for l in area_lines) + "\n"


def test_integer_compute_division_truncates_like_ibm():
    from omf.compiler.engine import BuildEngine

    src = _fixed(
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01  TOTAL-NUM   PIC 9(04) VALUE 0.",
        "01  TOTAL-AMT   PIC 9(04) VALUE 0.",
        "01  RATE        PIC 9V99  VALUE 0.",
        "PROCEDURE DIVISION.",
        "    COMPUTE TOTAL-AMT = (TOTAL-NUM / 11) * 11.",
        "    COMPUTE TOTAL-AMT = TOTAL-NUM / 11.",
        "    COMPUTE RATE = (TOTAL-NUM / 11) * 11.",
        "    COMPUTE TOTAL-AMT = 11 * TOTAL-NUM / 11.",
    )
    text = BuildEngine._fix_integer_division(src)
    out = text.splitlines()
    assert "(FUNCTION INTEGER-PART(TOTAL-NUM / 11))" in text
    assert "           COMPUTE TOTAL-AMT = TOTAL-NUM / 11." in out  # receiver truncates
    assert "           COMPUTE RATE = (TOTAL-NUM / 11) * 11." in out  # decimals: unchanged
    assert "           COMPUTE TOTAL-AMT = 11 * TOTAL-NUM / 11." in out  # (11*N)/11
    assert text.count("INTEGER-PART") == 1
    for line in out:
        assert len(line) <= 72
