"""The cockpit printer: a mini ESC/POS thermal printer (a ~58 mm roll), installed as an ordinary Windows printer and set
into the panel (a home cockpit's pedestal), printing what a real aircraft's printer would: the SimBrief OFP, the
VATSIM or IVAO controllers on the route, the departure's and arrival's ATIS (or METAR), and, in flight, only what
changed (``monitor``). Nothing here talks to the simulator: the receipts are built from the OFP and the web's feeds,
and go to the printer as raw bytes (``spool``).

- ``escpos``: the receipt's bytes and its text (the page's preview), side by side.
- ``ofp``: the OFP's sections, and the AIRAC cycle.
- ``network``: the controllers along the route (airports' positions on the flight's airports, centres on its FIRs,
  ``fir_aliases`` for the callsigns that aren't an FIR's code) and the ATIS-or-METAR for departure and arrival.
- ``monitor``: the live check in flight that prints only what changed.
"""
