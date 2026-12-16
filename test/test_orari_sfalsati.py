import re
from pathlib import Path

ACCOUNTS = Path(__file__).resolve().parent.parent / "accounts"


def _finestre(account):
    testo = (ACCOUNTS / account / "config.yml").read_text(encoding="utf-8")
    # Senza il marcatore run-dynamic riscrive gli orari a ogni lancio.
    assert re.search(r"(?m)^\s*#\s*finestre-fisse(?![\w-])", testo)
    riga = re.search(r"(?m)^working-hours:\s*\[([^\]]*)\]", testo).group(1)
    minuti = [int(h) * 60 + int(m) for h, m in re.findall(r"(\d+)\.(\d+)", riga)]
    return list(zip(minuti[::2], minuti[1::2]))


def test_i_due_profili_non_lavorano_mai_insieme():
    tutte = sorted(_finestre("rb.coach") + _finestre("roberto_buonomo_ifbbpro"))
    assert len(tutte) == 10
    assert all(inizio < fine for inizio, fine in tutte)
    # Una sessione sfora di 2-3 minuti la fine della finestra.
    for (_, fine), (inizio, _) in zip(tutte, tutte[1:]):
        assert inizio - fine >= 5
