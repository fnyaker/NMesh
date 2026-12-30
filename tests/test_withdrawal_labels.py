"""A button that takes something away must not read as giving it back.

"Take back a membership" was translated word for word, and in two languages the
word for *take back* is also the word for *resume* ("Reprendre") or for *undo
the last action* ("Cofnij") — the opposite of what the red button does.
"""
import re

import pytest

from src import i18n

# Every label that withdraws a right, a trust or a share.
WITHDRAWALS = (
    "console.revoke", "console.take_back_a_membership",
    "console.revoke_q", "console.stop_trusting", "net.retire", "net.remove",
    "contacts.share.revoke", "contacts.share.hint", "fleet.relationship_revoked",
)
# In that language, a word a person reads as "carry on" or "undo".
READS_BACKWARDS = {
    "fr": r"\brepren|\brepris|\brétabli",
    "pl": r"\bcof[nai]",
}


@pytest.mark.parametrize("language", sorted(READS_BACKWARDS))
@pytest.mark.parametrize("key", WITHDRAWALS)
def test_a_withdrawal_does_not_read_as_its_opposite(language, key):
    text = i18n.load(language)[key]
    assert not re.search(READS_BACKWARDS[language], text, re.IGNORECASE), text
