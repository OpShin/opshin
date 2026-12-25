#!opshin
"""
An escrow between a buyer and a seller, with an arbiter for disputes.

- Complete: the buyer releases the locked funds, the seller must receive the price.
- Refund: the seller refunds the buyer.
- Arbitrate: the arbiter splits the price between buyer and seller.

The actions have dense constructor ids (0, 1, 2), so the isinstance checks on the redeemer
compile to a single case distinction on the constructor id (other ids fail), and destructuring
the shares compiles to a case per element (which also checks the number of shares).
"""

from opshin.prelude import *
from opshin.std.integrity import check_integrity


@dataclass
class EscrowDatum(PlutusData):
    CONSTR_ID = 0
    buyer: PubKeyHash
    seller: PubKeyHash
    arbiter: PubKeyHash
    price: int


@dataclass
class Complete(PlutusData):
    CONSTR_ID = 0


@dataclass
class Refund(PlutusData):
    CONSTR_ID = 1


@dataclass
class Arbitrate(PlutusData):
    CONSTR_ID = 2
    # [buyer share, seller share]
    shares: List[int]


EscrowAction = Union[Complete, Refund, Arbitrate]


def paid_to(tx: TxInfo, pkh: PubKeyHash) -> int:
    """The lovelace paid to the public key hash by the transaction"""
    credential = PubKeyCredential(pkh)
    paid = 0
    for output in tx.outputs:
        if output.address.payment_credential == credential:
            paid += output.value.get(b"", {b"": 0}).get(b"", 0)
    return paid


def validator(context: ScriptContext) -> None:
    datum: EscrowDatum = own_datum_unsafe(context)
    check_integrity(datum)
    action: EscrowAction = context.redeemer
    tx = context.transaction
    if isinstance(action, Complete):
        assert datum.buyer in tx.signatories, "Buyer must sign"
        assert paid_to(tx, datum.seller) >= datum.price, "Seller is not paid"
    elif isinstance(action, Refund):
        assert datum.seller in tx.signatories, "Seller must sign"
        assert paid_to(tx, datum.buyer) >= datum.price, "Buyer is not refunded"
    elif isinstance(action, Arbitrate):
        assert datum.arbiter in tx.signatories, "Arbiter must sign"
        buyer_share, seller_share = action.shares
        assert (
            buyer_share >= 0
            and seller_share >= 0
            and buyer_share + seller_share == datum.price
        ), "Invalid shares"
        assert paid_to(tx, datum.buyer) >= buyer_share, "Buyer share is not paid"
        assert paid_to(tx, datum.seller) >= seller_share, "Seller share is not paid"
