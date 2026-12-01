"""What the market-data tests of storage share: records of every kind, made at a given time, and
their validation (the Stage 2 plan's U6)."""

from __future__ import annotations

import itertools
import json
from decimal import Decimal

from atp.marketdata import (
    BookSnapshot,
    BookUpdate,
    FundingRate,
    MarketDataValidator,
    MarketItem,
    MarketMetadata,
    MarketRef,
    OhlcvBar,
    Stream,
    StreamLimits,
    Ticker,
    Trade,
    Validated,
    ValidationLimits,
    VenueState,
    evidence_id,
)

SECOND = 1_000_000_000
NOW = 1_763_600_000 * SECOND
LIMITS = ValidationLimits(
    streams=tuple(
        StreamLimits(stream=stream, stale_after_ns=SECOND, invalid_after_ns=10 * SECOND)
        for stream in Stream
    ),
    max_event_ahead_ns=SECOND,
    duplicate_memory=1_000,
    outlier_limit=Decimal("0.5"),
    outlier_confirmations=2,
    inconsistency_limit=Decimal("0.5"),
    minimum_other_venues=2,
)
LINEAGE = {
    "source": "wss://example/ws",
    "adapter": "atp.exchange.example",
    "adapter_version": "1.0",
}
_keys = itertools.count()

Fields = dict[str, object]


def market(kind: str = "spot", venue: str = "example") -> Fields:
    fields: Fields = {
        "venue": venue,
        "base": "BTC",
        "quote": "USDT",
        "instrument_type": kind,
    }
    if kind == "perpetual":
        fields["settle"] = "USDT"
    return fields


AT_RECEIPT = -1
"""An event time equal to the receipt time."""


def common(
    stream: Stream,
    market: Fields | None,
    *,
    receive: int = NOW,
    event: int | None = AT_RECEIPT,
) -> Fields:
    if event == AT_RECEIPT:
        event = receive
    ref = None if market is None else MarketRef.from_json(json.dumps(market))
    venue = "example" if ref is None else ref.venue
    fields: Fields = {
        "evidence_id": evidence_id(
            venue=venue, stream=stream, market=ref, venue_key=str(next(_keys))
        ),
        "lineage": LINEAGE,
        "receive_time_ns": receive,
    }
    if event is not None:
        fields |= {"event_time_ns": event, "event_time_resolution": "millisecond"}
    if market is not None:
        fields["market"] = market
    return fields


def trade(price: str = "100.50", *, receive: int = NOW, **extra: object) -> Trade:
    fields = common(Stream.TRADES, market(), receive=receive)
    return Trade.from_json(
        json.dumps({**fields, "price": price, "quantity": "0.00120", **extra})
    )


def levels(*pairs: tuple[str, str]) -> list[Fields]:
    return [{"price": price, "quantity": quantity} for price, quantity in pairs]


def items(receive: int = NOW) -> list[MarketItem]:
    """One item of each kind, with optional fields given and left out, in amounts of many
    forms."""
    at = {"receive": receive}
    return [
        MarketMetadata.from_json(
            json.dumps(
                {
                    **common(Stream.MARKETS, market(), **at),
                    "venue_symbol": "BTC-USDT",
                    "status": "trading",
                    "price_increment": "0.01",
                    "quantity_increment": "0.00000100",
                    "minimum_notional": "5",
                }
            )
        ),
        MarketMetadata.from_json(
            json.dumps(
                {
                    **common(Stream.MARKETS, market("perpetual"), event=None, **at),
                    "venue_symbol": "BTC-USDT-SWAP",
                    "status": "halted",
                    "contract_size": "0.01",
                    "minimum_quantity": "1E-8",
                }
            )
        ),
        Ticker.from_json(
            json.dumps(
                {
                    **common(Stream.TICKER, market(), **at),
                    "bid": "99.990",
                    "bid_size": "3",
                    "ask": "100.01",
                    "ask_size": "0.5",
                    "last": "100",
                    "base_volume_24h": "123456789.123456789",
                }
            )
        ),
        Ticker.from_json(
            json.dumps({**common(Stream.TICKER, market(), **at), "last": "1.5E+3"})
        ),
        trade(receive=receive),
        trade(
            "0.000000000000000000000000000000001",
            receive=receive,
            taker_side="sell",
            venue_trade_id='t-1 "quoted", with commas',
        ),
        BookSnapshot.from_json(
            json.dumps(
                {
                    **common(Stream.BOOK, market(), **at),
                    "bids": levels(("100", "1.0"), ("99.5", "2")),
                    "asks": levels(("101", "0.10")),
                    "sequence": 42,
                }
            )
        ),
        BookSnapshot.from_json(
            json.dumps(
                {
                    **common(Stream.BOOK, market(), event=None, **at),
                    "bids": [],
                    "asks": levels(("101", "1")),
                }
            )
        ),
        BookUpdate.from_json(
            json.dumps(
                {
                    **common(Stream.BOOK, market(), **at),
                    "bids": levels(("100", "0")),
                    "asks": [],
                    "first_sequence": 43,
                    "last_sequence": 45,
                    "previous_sequence": 42,
                }
            )
        ),
        OhlcvBar.from_json(
            json.dumps(
                {
                    **common(Stream.OHLCV, market(), event=None, **at),
                    "interval_seconds": 60,
                    "open_time_ns": receive - 60 * SECOND,
                    "open": "100",
                    "high": "101.25",
                    "low": "99",
                    "close": "100.10",
                    "base_volume": "12.5",
                    "quote_volume": "1250.00",
                    "closed": True,
                }
            )
        ),
        OhlcvBar.from_json(
            json.dumps(
                {
                    **common(Stream.OHLCV, market(), **at),
                    "interval_seconds": 3600,
                    "open_time_ns": receive - SECOND,
                    "open": "100",
                    "high": "100",
                    "low": "100",
                    "close": "100",
                    "base_volume": "0",
                    "closed": False,
                }
            )
        ),
        FundingRate.from_json(
            json.dumps(
                {
                    **common(Stream.FUNDING, market("perpetual"), **at),
                    "rate": "-0.000125",
                    "funding_time_ns": receive + 3600 * SECOND,
                    "interval_seconds": 28_800,
                }
            )
        ),
        VenueState.from_json(
            json.dumps(
                {
                    **common(Stream.VENUE_STATUS, None, **at),
                    "venue": "example",
                    "status": "unavailable",
                    "cause": "timeout",
                }
            )
        ),
    ]


def validated(item: MarketItem, now: int = NOW) -> Validated[MarketItem]:
    validator = MarketDataValidator(LIMITS)
    if isinstance(item, BookUpdate):
        # An update is validated after its market's snapshot, by the same validator.
        snapshot = BookSnapshot.from_json(
            json.dumps(
                {
                    **common(
                        Stream.BOOK,
                        item.market.model_dump(mode="json"),
                        receive=item.receive_time_ns,
                    ),
                    "bids": [],
                    "asks": [],
                }
            )
        )
        assert isinstance(
            validator.validate(snapshot, now_ns=now, drifting_venues=frozenset()),
            Validated,
        )
    result = validator.validate(item, now_ns=now, drifting_venues=frozenset())
    assert isinstance(result, Validated), result
    return result
