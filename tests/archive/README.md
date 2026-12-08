# Archived strategy tests

Tests for strategies that were dropped or parked. They are excluded from the
default `pytest` run (see `pytest.ini`) so shared-code refactors are not held
up by code that no longer trades.

Run one on demand with an explicit path:

```bash
pytest tests/archive/treasury_auction_cycle
pytest tests/archive            # everything archived
```

They passed when archived but are not maintained: if shared code (indicators,
backtesting, database) changed since, an archived test may need updating
before it is meaningful again. When a strategy is dropped, move its tests here
under a directory named for the strategy.
