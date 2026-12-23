import stat

import pytest
from dotenv import dotenv_values

from app.set_kashier import Refused, save

GOOD = ("MID-12-345", "aaaa-bbbb-cccc", "ksk_test_abc$1#x")


def test_saves_test_keys_and_keeps_the_rest(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nKASHIER_MODE=simulation\nKASHIER_MID=\nLAST=2")
    save(env, *GOOD)
    values = dotenv_values(env)
    assert (values["OTHER"], values["LAST"], values["KASHIER_MODE"]) == ("1", "2", "test")
    assert (values["KASHIER_MID"], values["KASHIER_API_KEY"], values["KASHIER_SECRET_KEY"]) == GOOD
    assert env.read_text().count("KASHIER_MODE=") == 1
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


@pytest.mark.parametrize("bad", [("MID-1-1", "k", "ksk_live_x"), ("", "k", "s"), ("MID-1-1", "k", ""), ("12", "k", "s"),
                                 ("MID-1-1", "a b", "s"), ("MID-1-1", "a'b", "s"), ("MID-1-1", "same", "same"),
                                 ("MID-1-1", "ksk_test_x", "k")])
def test_wrong_values_change_nothing(tmp_path, bad):
    env = tmp_path / ".env"
    env.write_text("KASHIER_MODE=simulation\n")
    with pytest.raises(Refused):
        save(env, *bad)
    assert env.read_text() == "KASHIER_MODE=simulation\n"
