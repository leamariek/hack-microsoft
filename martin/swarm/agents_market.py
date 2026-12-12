"""MKT agent: sells scrap metals and structural parts we hold in orbit when a buyer is bidding.

Rules:
- Only proposes validated post_market_order SELL orders (client.actions builders).
- Never sends comms or any message to other companies, never shares strategy.
- Ignores unsolicited offers (it only reads view.inventory and view.p2p_bid).
- Optional software listing for our ascent program, off unless enable_listing=True.
Tolerates any missing value on the view: unknown means skip.
"""
from __future__ import annotations

from client import actions as A
from swarm.contract import Proposal

SELLABLE = ("metals", "structural_parts")
NODES = ("leo_return", "meo_ring", "geo_ring")
MIN_QTY_T = 0.1
MAX_QTY_T = 500.0
BID_DISCOUNT = 0.98   # ask slightly under the bid so the order crosses
TTL_TICKS = 60


def _num(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


class Market:
    name = "market"

    def __init__(self, enable_listing: bool = False, listing_node: str = "leo_return",
                 listing_price: float = 25000.0, nodes=NODES):
        self.enable_listing = enable_listing
        self.listing_node = listing_node
        self.listing_price = float(listing_price)
        self.nodes = tuple(nodes)
        self._listed = False
        self._seq = 0

    def _bid(self, view, commodity):
        fn = getattr(view, "p2p_bid", None)
        if not callable(fn):
            return None
        try:
            return _num(fn(commodity))
        except Exception:
            return None

    def _inventory(self, view, node):
        fn = getattr(view, "inventory", None)
        if not callable(fn):
            return {}
        try:
            inv = fn(node)
        except Exception:
            return {}
        return inv if isinstance(inv, dict) else {}

    def wake(self, view) -> list[Proposal]:
        out: list[Proposal] = []
        tick = getattr(view, "tick", None)
        for node in self.nodes:
            inv = self._inventory(view, node)
            for com in SELLABLE:
                qty = _num(inv.get(com))
                if qty is None or qty < MIN_QTY_T:
                    continue
                bid = self._bid(view, com)
                if bid is None or bid <= 0:
                    continue
                q = round(min(qty, MAX_QTY_T), 3)
                price = round(bid * BID_DISCOUNT, 2)
                try:
                    act = A.post_market_order(node, com, "sell", price, q, ttl_ticks=TTL_TICKS)
                    A.validate(act)
                except A.SchemaError:
                    continue
                self._seq += 1
                out.append(Proposal(
                    agent=self.name, kind="actions",
                    reason=(f"We hold {q} t of {com.replace('_', ' ')} at {node} and a buyer bids "
                            f"${bid:,.0f} per tonne, so we offer it at ${price:,.0f} per tonne."),
                    actions=[act], est_cost_usd=0.0,
                    evidence={"node": node, "commodity": com, "held_t": qty, "bid_per_t": bid,
                              "ask_per_t": price, "qty_t": q, "est_proceeds_usd": round(price * q, 2),
                              "tick": tick},
                    intent=f"sell_{com}_{node}"))
        if self.enable_listing and not self._listed:
            try:
                act = A.build("publish_service_listing", service_kind="software_license",
                              node_id=self.listing_node, unit_price=self.listing_price, capacity=1.0,
                              description="Ascent guidance software license, qualified on the flight stand.")
                A.validate(act)
                self._listed = True
                out.append(Proposal(
                    agent=self.name, kind="actions",
                    reason=f"Listing a license for our ascent software at ${self.listing_price:,.0f}.",
                    actions=[act], est_cost_usd=0.0,
                    evidence={"node": self.listing_node, "unit_price": self.listing_price},
                    intent="list_ascent_software"))
            except A.SchemaError:
                pass
        return out


if __name__ == "__main__":
    class V:
        tick = 10

        def __init__(self, inv, bids):
            self._inv, self._bids = inv, bids

        def inventory(self, node):
            return self._inv.get(node, {})

        def p2p_bid(self, c):
            return self._bids.get(c)

    m = Market()
    ps = m.wake(V({"leo_return": {"metals": 12.5, "structural_parts": 3, "lox": 40}},
                  {"metals": 900.0, "structural_parts": 3600.0}))
    assert len(ps) == 2 and all(p.kind == "actions" for p in ps)
    for p in ps:
        for a in p.actions:
            A.validate(a)
            assert a["kind"] == "post_market_order" and a["side"] == "sell"
    print("PASS sells metals and structural parts when a buyer bids")

    assert Market().wake(V({"leo_return": {"metals": 12.5}}, {})) == []
    print("PASS no buyer means no order")

    class NoBid:
        tick = 1

        def inventory(self, node):
            return {"metals": 5}
    assert Market().wake(NoBid()) == []
    print("PASS view without p2p_bid is skipped")

    class Broken:
        pass
    assert Market().wake(Broken()) == []
    print("PASS missing view values are tolerated")

    big = Market().wake(V({"meo_ring": {"metals": 900}}, {"metals": 500.0}))
    assert big[0].actions[0]["quantity"] == 500.0
    print("PASS quantity capped at 500 t")

    allp = ps + big
    assert not any(a["kind"] == "send_comms" for p in allp for a in p.actions)
    print("PASS never sends comms")

    lm = Market(enable_listing=True)
    lp = lm.wake(V({}, {}))
    assert len(lp) == 1 and lp[0].actions[0]["kind"] == "publish_service_listing"
    A.validate(lp[0].actions[0])
    assert lm.wake(V({}, {})) == []
    print("PASS optional listing validates and is proposed once")
    assert Market().wake(V({}, {})) == []
    print("PASS listing off by default")
