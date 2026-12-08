"""Hermetic tests for the Treasury auction calendar: tenor labels and cluster grouping."""

import pandas as pd
import pytest

from research.killed.treasury_auction_cycle import pit_check
from research.killed.treasury_auction_cycle.auctions_pull import nominal_tenor


@pytest.mark.parametrize("term,expected", [
    ("2-Year", "2-Year"), ("1-Year 11-Month", "2-Year"), ("1-Year 10-Month", "2-Year"),
    ("3-Year", "3-Year"), ("4-Year 4-Month", "5-Year"), ("4-Year 10-Month", "5-Year"),
    ("5-Year", "5-Year"), ("6-Year 11-Month", "7-Year"), ("9-Year 8-Month", "10-Year"),
    ("9-Year 10-Month", "10-Year"), ("19-Year 6-Month", "20-Year"), ("29-Year 4-Month", "30-Year"),
])
def test_tenor_is_the_auctions_own_not_the_reopened_securitys_origin(term, expected):
    assert nominal_tenor(term) == expected


def test_unparseable_term_is_none():
    assert nominal_tenor("26-Week") is None


def _auctions(rows):
    df = pd.DataFrame(rows, columns=["auction_date", "term", "cluster"])
    df["auction_date"] = pd.to_datetime(df.auction_date)
    df["announce_date"] = df.auction_date - pd.Timedelta(days=6)
    return df


def test_clusters_group_by_contiguity_not_calendar_month(monkeypatch):
    # The 2-year at the end of April and the 5- and 7-year at the start of May are one cluster;
    # the same family's next cluster is a month later.
    rows = [("2020-04-28", "2-Year", "end"), ("2020-04-29", "5-Year", "end"),
            ("2020-04-30", "7-Year", "end"),
            ("2020-05-26", "2-Year", "end"), ("2020-05-27", "5-Year", "end"),
            ("2020-05-28", "7-Year", "end"),
            ("2020-05-12", "3-Year", "mid"), ("2020-05-13", "10-Year", "mid"),
            ("2020-05-14", "30-Year", "mid"),
            ("2020-05-20", "20-Year", "other")]
    monkeypatch.setattr(pit_check, "load", lambda: _auctions(rows))
    a = pit_check.anchors()
    assert list(a.cluster) == ["end", "mid", "end"]
    assert list(a.first_auction) == list(pd.to_datetime(["2020-04-28", "2020-05-12", "2020-05-26"]))
    assert list(a.last_auction.dt.day) == [30, 14, 28]


def test_a_split_week_is_one_cluster(monkeypatch):
    # Holiday week: 2-year Mon, 5- and 7-year after a 4-day gap is still within one cluster.
    rows = [("2021-12-27", "2-Year", "end"), ("2021-12-28", "5-Year", "end"),
            ("2021-12-30", "7-Year", "end")]
    monkeypatch.setattr(pit_check, "load", lambda: _auctions(rows))
    a = pit_check.anchors()
    assert len(a) == 1 and a.n.iloc[0] == 3
