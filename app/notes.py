"""Product notes the demo agent may cite as "notes:<section>".

These are the only facts it may state that are not on the screen. Anything that
is in neither place gets an honest "I'm not sure" or "Haulbase doesn't do that".
"""

NOTES: dict[str, str] = {
    "overview": "Haulbase is freight booking and tracking for companies that ship pallets by road in Europe. "
                "You book trucks from vetted carriers, track every load and see delays early.",
    "booking": "A booking takes three steps: route, cargo, quotes. Quotes come back from every connected carrier at once, "
               "sorted by price. A truck takes 1 to 33 pallets and at most 24,000 kg. Temperature-controlled loads (2 to 8 °C) cost €180 extra. "
               "The carrier confirms the pickup slot within 2 hours.",
    "tracking": "Each shipment has a status timeline, the carrier's delay reason, team notes and its documents: "
                "the CMR consignment note, the delivery note and, after delivery, the proof of delivery.",
    "alerts": "Delay alerts go out by email or text message. A weekly spend report arrives on Mondays. Each person sets this under Settings.",
    "carriers": "Carriers are scored on on-time delivery over 90 days and on your team's ratings after each delivery.",
    "pricing": "Starter is free for up to 10 shipments a month. Team costs €249 a month with unlimited shipments and 5 seats. "
               "Enterprise is priced per contract and adds single sign-on and ERP integration.",
    "integrations": "Enterprise connects to SAP S/4HANA and Microsoft Dynamics through the API. "
                    "Team and Enterprise get webhooks on every status change. Every plan can export shipments to CSV.",
    "coverage": "Road freight inside the EU, Switzerland and Norway. No UK lanes yet. "
                "Haulbase does not do ocean freight, air freight, parcels or customs brokerage. You can attach your broker's documents to a shipment.",
    "security": "Data is stored in Frankfurt and processed under GDPR. A SOC 2 Type II audit is in progress and not finished.",
    "onboarding": "Most teams are set up in a day. Past shipments can be imported from a CSV file.",
}


def render() -> str:
    return "\n".join(f"[notes:{k}] {v}" for k, v in NOTES.items())
