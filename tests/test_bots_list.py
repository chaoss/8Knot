from unittest.mock import MagicMock, patch

import pandas as pd

import _bots


def test_get_bots_list_returns_set_of_truncated_ids():
    dbm = MagicMock()
    dbm.run_query.return_value = pd.DataFrame({"cntrb_id": ["1234567890123456extra", "bot-short"]})

    with patch.object(_bots, "CollectOSSManager", return_value=dbm):
        result = _bots.get_bots_list()

    assert isinstance(result, set)
    assert result == {"123456789012345", "bot-short"}
