"""The 'check' command finds mistakes in a sources file."""
from ukhe import cli


def test_check_finds_duplicates_and_bad_rows(tmp_path, capsys):
    (tmp_path / "s.csv").write_text(
        "Organisation,Events_URL,County,Enabled,Read\n"
        "Alresford Society,https://a.org/talks,Hampshire,Yes,\n"
        "Alresford Society,https://a.org/events,Hampshire,Yes,\n"
        "No Address Group,,Dorset,Yes,\n"
        "Odd Read,https://b.org,Dorset,Yes,maybe\n", encoding="utf-8")
    (tmp_path / "settings.toml").write_text('[regions.test]\nsources = "s.csv"\n', encoding="utf-8")
    old = cli.ROOT
    cli.ROOT = str(tmp_path)
    try:
        assert cli.main(["--settings", str(tmp_path / "settings.toml"), "check"]) == 1
    finally:
        cli.ROOT = old
    out = capsys.readouterr().out
    assert "'Alresford Society' is also on line 2" in out
    assert "'No Address Group' has no valid events address" in out
    assert "Read must be empty" in out
